"""A small HTTPS client for the public sources this tool reads.

- It talks only to hosts that were allowed first: the certificate logs, crt.sh and the domain
  registries. A name found in a certificate is never one of them, so the tool can't open a
  suspicious site even by mistake. Redirects are not followed, for the same reason.
- Answers are untrusted: every read has a size cap, also after unpacking gzip.
- Connections are kept open, and 429 and 5xx answers make it wait and slow down.
"""

from __future__ import annotations

import contextlib
import http.client
import threading
import time
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

USER_AGENT = "ct-names-reader/0.1"
_RETRY = frozenset({429, 500, 502, 503, 504})
_MAX_GAP = 5.0  # seconds between requests to one host, when it keeps saying "too many"

Connect = Callable[[str, float], http.client.HTTPConnection]


class FetchError(Exception):
    """A request that failed for good. `status` is the HTTP status, if there was one."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class BadAnswerError(FetchError):
    """An answer arrived but can't be used: too large, or broken."""


def _connect(host: str, timeout: float) -> http.client.HTTPConnection:
    return http.client.HTTPSConnection(host, timeout=timeout)


def gunzip(raw: bytes, max_bytes: int) -> bytes:
    """Unpack gzip without ever holding more than `max_bytes` + 1 bytes of output."""
    out = b""
    while raw:
        d = zlib.decompressobj(wbits=31)
        try:
            out += d.decompress(raw, max_bytes + 1 - len(out))
        except zlib.error as e:
            raise BadAnswerError("broken gzip data") from e
        if len(out) > max_bytes:
            raise BadAnswerError(f"more than {max_bytes:,} bytes after unpacking")
        if not d.eof:
            raise BadAnswerError("gzip data is cut off")
        raw = d.unused_data
    return out


def retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a Retry-After header: a number of seconds or a date."""
    if not value:
        return None
    if value.strip().isdecimal():
        return float(value.strip()[:9])
    try:
        when = parsedate_to_datetime(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


class Client:
    def __init__(
        self,
        connect: Connect = _connect,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_wait: float = 60.0,
    ) -> None:
        self._connect = connect
        self._sleep = sleep
        self._clock = clock
        self._max_wait = max_wait
        self._gap: dict[str, float] = {}  # allowed hosts, and the seconds between requests
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()
        self._local = threading.local()
        self._open: list[http.client.HTTPConnection] = []
        self.deadline: float | None = None  # on `clock`; no retry waits past it

    def allow(self, host: str, gap: float = 0.0) -> None:
        if not host:
            raise FetchError("an address without a host")
        with self._lock:
            self._gap[host] = max(gap, self._gap.get(host, 0.0))

    def close(self) -> None:
        with self._lock:
            for conn in self._open:
                conn.close()
            self._open.clear()

    def get(self, url: str, max_bytes: int, timeout: float = 20.0, tries: int = 4) -> bytes:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or parts.netloc != host or host not in self._gap:
            raise FetchError("refused: not an allowed https address")
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        error = FetchError(f"{host}: no answer")
        for attempt in range(tries):
            self._wait_turn(host)
            wait = 2.0**attempt
            try:
                status, header, body = self._send(host, target, max_bytes, timeout)
            except (OSError, http.client.HTTPException) as e:
                self._drop(host)
                error = FetchError(f"{host}: {type(e).__name__}")
            else:
                if status == 200:
                    return gunzip(body, max_bytes) if body[:2] == b"\x1f\x8b" else body
                error = FetchError(f"{host} answered {status}", status)
                if status not in _RETRY:
                    raise error
                asked = retry_after(header, datetime.now(UTC))
                wait = max(wait, asked or 0.0)
                self._slow_down(host, status, wait)
            too_late = self.deadline is not None and self._clock() + wait > self.deadline
            if wait > self._max_wait or too_late:
                raise error
            if attempt + 1 < tries:
                self._sleep(wait)
        raise error

    def _wait_turn(self, host: str) -> None:
        with self._lock:
            now = self._clock()
            at = max(now, self._next.get(host, 0.0))
            self._next[host] = at + self._gap[host]
        if at > now:
            self._sleep(at - now)

    def _slow_down(self, host: str, status: int, wait: float) -> None:
        """Hold back every thread for this host, and space later requests out after a 429."""
        with self._lock:
            self._next[host] = max(self._next.get(host, 0.0), self._clock() + wait)
            if status == 429:
                self._gap[host] = min(_MAX_GAP, max(0.1, self._gap[host] * 2))

    def _connections(self) -> dict[str, http.client.HTTPConnection]:
        found: dict[str, http.client.HTTPConnection] | None = getattr(self._local, "conns", None)
        if found is None:
            found = {}
            self._local.conns = found
        return found

    def _drop(self, host: str) -> None:
        conn = self._connections().pop(host, None)
        if conn is not None:
            with contextlib.suppress(OSError):
                conn.close()

    def _send(
        self, host: str, target: str, max_bytes: int, timeout: float
    ) -> tuple[int, str | None, bytes]:
        conns = self._connections()
        conn = conns.get(host)
        if conn is None:
            conn = conns[host] = self._connect(host, timeout)
            with self._lock:
                self._open.append(conn)
        conn.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        resp = conn.getresponse()
        body = bytearray()
        give_up = self._clock() + 3 * timeout  # against an answer that trickles in for ever
        while chunk := resp.read1(65536):
            body += chunk
            if len(body) > max_bytes:
                self._drop(host)
                raise BadAnswerError(f"{host}: more than {max_bytes:,} bytes")
            if self._clock() > give_up:
                raise TimeoutError
        if resp.length:  # the connection broke early, and read1() does not say so
            raise http.client.IncompleteRead(bytes(body), resp.length)
        return resp.status, resp.headers.get("Retry-After"), bytes(body)
