"""Search crt.sh, which holds certificates from every log, for names with a brand word in them.

It is a free service that is often busy, so this waits 20 seconds between searches and tries each
one twice. An empty answer is not trusted: the brand's real site has certificates too, so a
search that doesn't return it did not work.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from egy_ioc.brands import BRANDS

from nasb_watch.names import clean_name
from nasb_watch.web import Client, FetchError

HOST = "crt.sh"
GAP = 20.0
_MAX_ANSWER = 60_000_000
_WORD = re.compile(r"[a-z0-9][a-z0-9-]{2,38}[a-z0-9]")

# "vodafone", "etisalat" and "orange" alone return far too many real sites.
WORDS = (
    "instapay",
    "fawry",
    "cibeg",
    "banquemisr",
    "bankmisr",
    "banqueducaire",
    "egyptpost",
    "telecomegypt",
    "digitalegypt",
    "vodafonecash",
    "vodafone-cash",
    "etisalatcash",
    "orangecash",
)


@dataclass(frozen=True, slots=True)
class Found:
    names: dict[str, datetime | None]  # name -> when a log first took it, as far as we know
    rows: int
    complete: bool | None  # None: no real site contains this word, so there is nothing to check


def _logged_at(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def parse_answer(word: str, raw: bytes) -> Found:
    try:
        rows: Any = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise FetchError("crt.sh did not answer with JSON") from e
    if not isinstance(rows, list):
        raise FetchError("crt.sh answered in an unexpected format")
    names: dict[str, datetime | None] = {}
    items: list[Any] = rows  # pyright: ignore[reportUnknownVariableType]
    for row in items:
        if not isinstance(row, dict):
            continue
        cells: dict[str, Any] = row  # pyright: ignore[reportUnknownVariableType]
        # Some answers leave out the log time. The certificate starts about then too.
        when = _logged_at(cells.get("entry_timestamp")) or _logged_at(cells.get("not_before"))
        values: Iterable[str] = f"{cells.get('name_value')}\n{cells.get('common_name')}".split("\n")
        for value in values:
            name = clean_name(value)
            if name is None:
                continue
            old = names.get(name)
            names[name] = min(old, when) if old and when else old or when
    real = [d for b in BRANDS for d in b.official if word in d]
    complete = any(n == d or n.endswith("." + d) for n in names for d in real) if real else None
    return Found(names, len(items), complete)


def search(client: Client, word: str) -> Found:
    if not _WORD.fullmatch(word):
        raise FetchError("a search word is 4 to 40 letters, digits or hyphens")
    client.allow(HOST, gap=GAP)
    url = f"https://{HOST}/?q=%25{word}%25&output=json&exclude=expired"
    return parse_answer(word, client.get(url, _MAX_ANSWER, timeout=90.0, tries=2))
