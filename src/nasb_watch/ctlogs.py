"""New names from public certificate logs, read through "names tiles".

A static certificate log is a set of plain files. Some operators also publish
`tile/names/<path>`: one JSON line per certificate with its host names, 256 lines a file. That
is an extra of their log software, not part of the standard, so logs without it are skipped.
The log's signature and hashes are not checked: this tool looks for leads, not proof.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from nasb_watch.names import clean_name
from nasb_watch.web import BadAnswerError, Client, FetchError

LOG_LIST_HOST = "www.gstatic.com"
LOG_LIST_URL = f"https://{LOG_LIST_HOST}/ct/log_list/v3/log_list.json"
TILE = 256  # entries in one tile
_MAX_LOG_LIST = 5_000_000
_MAX_CHECKPOINT = 10_000
_MAX_TILE = 8_000_000  # a normal tile is about 40 KB unpacked
_EARLIEST = datetime(2013, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Log:
    name: str
    url: str  # ends with "/"
    start: datetime  # it takes certificates that expire from here ...
    end: datetime  # ... to here


@dataclass(frozen=True, slots=True)
class Tile:
    number: int
    entries: int = 0
    names: tuple[str, ...] = ()
    odd: int = 0  # names or lines that could not be used
    first: datetime | None = None
    last: datetime | None = None
    skipped: bool = False  # too large or not readable, so none of it was checked


def _time(value: Any) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def parse_log_list(raw: bytes) -> list[Log]:
    """Usable static logs from the list that Chrome publishes."""
    logs: list[Log] = []
    try:
        for operator in json.loads(raw)["operators"]:
            for item in operator.get("tiled_logs", []):
                url: str = item["monitoring_url"]
                span = item.get("temporal_interval")
                if "usable" not in item["state"] or not span or not url.startswith("https://"):
                    continue
                logs.append(
                    Log(
                        str(item["description"]),
                        url.rstrip("/") + "/",
                        _time(span["start_inclusive"]),
                        _time(span["end_exclusive"]),
                    )
                )
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise FetchError("the list of certificate logs has an unexpected format") from e
    return logs


def fetch_logs(client: Client) -> list[Log]:
    client.allow(LOG_LIST_HOST)
    logs = parse_log_list(client.get(LOG_LIST_URL, _MAX_LOG_LIST))
    for log in logs:
        client.allow(urlsplit(log.url).hostname or "")
    return logs


def current(logs: list[Log], now: datetime) -> list[Log]:
    """The logs that take a normal 90-day certificate issued today."""
    expiry = now + timedelta(days=89)
    return [x for x in logs if x.start <= expiry < x.end]


def tile_path(number: int) -> str:
    """1234067 becomes "x001/x234/067"."""
    path = f"{number % 1000:03d}"
    while number >= 1000:
        number //= 1000
        path = f"x{number % 1000:03d}/{path}"
    return path


def log_size(client: Client, log: Log) -> int:
    """Entries in the log now: the second line of its checkpoint."""
    lines = client.get(log.url + "checkpoint", _MAX_CHECKPOINT).split(b"\n")
    if len(lines) < 3 or not lines[1].isdigit() or len(lines[1]) > 15:
        raise FetchError(f"{log.name}: unexpected checkpoint")
    return int(lines[1])


def _logged_at(value: Any, now: datetime) -> datetime | None:
    if not isinstance(value, int) or not 0 < value < 10**14:
        return None
    when = datetime.fromtimestamp(value / 1000, UTC)
    return when if _EARLIEST <= when <= now + timedelta(days=1) else None


def parse_tile(number: int, raw: bytes) -> Tile:
    """Names in one tile. Bad lines and odd names are counted, never fatal."""
    names: dict[str, None] = {}
    times: list[datetime] = []
    entries = odd = 0
    now = datetime.now(UTC)
    for line in raw.splitlines()[:TILE]:
        try:
            item: Any = json.loads(line)
            found: list[Any] = item.get("DNS") or []
            subject: dict[str, Any] = item.get("Subject") or {}
            common = subject.get("CommonName")
        except (ValueError, TypeError, AttributeError, RecursionError):
            odd += 1
            continue
        entries += 1
        if not isinstance(found, list):  # pyright: ignore[reportUnnecessaryIsInstance]
            odd += 1
            found = []
        for value in found:
            name = clean_name(value)
            if name is None:
                odd += 1
            else:
                names[name] = None
        # The common name is often a company or a repeat, so an odd one is not worth counting.
        if (name := clean_name(common)) is not None:
            names[name] = None
        if (when := _logged_at(item.get("Timestamp"), now)) is not None:
            times.append(when)
    return Tile(
        number,
        entries,
        tuple(names),
        odd,
        min(times, default=None),
        max(times, default=None),
    )


def _fetch_tile(client: Client, log: Log, number: int) -> Tile:
    try:
        raw = client.get(f"{log.url}tile/names/{tile_path(number)}", _MAX_TILE)
    except BadAnswerError:
        return Tile(number, skipped=True)
    return parse_tile(number, raw)


def read_tiles(
    client: Client,
    log: Log,
    first: int,
    stop: int,
    workers: int = 4,
    deadline: float | None = None,
) -> Iterator[Tile]:
    """Tiles `first` to `stop` - 1 in order, a few at a time. Ends early at the deadline."""
    pool = ThreadPoolExecutor(workers)
    waiting: deque[Future[Tile]] = deque()
    upcoming = iter(range(first, stop))
    try:
        while True:
            while len(waiting) < workers * 3 and (n := next(upcoming, None)) is not None:
                waiting.append(pool.submit(_fetch_tile, client, log, n))
            if not waiting or (deadline is not None and time.monotonic() > deadline):
                return
            yield waiting.popleft().result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
