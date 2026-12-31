"""The HTTPS client against a real server on this machine."""

from __future__ import annotations

import gzip
import http.client
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nasb_watch.web import BadAnswerError, Client, FetchError, gunzip, retry_after

Answer = tuple[int, dict[str, str], bytes]


class Site:
    def __init__(self) -> None:
        self.answers: dict[str, list[Answer]] = {}
        self.seen: list[tuple[str, int, str | None]] = []  # path, client port, user agent
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                outer.seen.append(
                    (self.path, self.client_address[1], self.headers.get("User-Agent"))
                )
                queue = outer.answers.get(self.path, [(404, {}, b"")])
                status, headers, body = queue.pop(0) if len(queue) > 1 else queue[0]
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.sleeps: list[float] = []
        self.client = Client(connect=self.connect, sleep=self.sleeps.append, clock=lambda: 0.0)
        self.client.allow("log.test")

    def connect(self, host: str, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=timeout)


class CutOff(BaseHTTPRequestHandler):
    """Promises more than it sends, once. Then it answers in full."""

    calls = 0

    def do_GET(self) -> None:
        CutOff.calls += 1
        self.send_response(200)
        self.send_header("Content-Length", "10")
        self.end_headers()
        self.wfile.write(b"01234" if CutOff.calls == 1 else b"0123456789")

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_a_cut_off_answer_is_asked_again() -> None:
    CutOff.calls = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), CutOff)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    client = Client(
        connect=lambda host, timeout: http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=timeout
        ),
        sleep=lambda _: None,
    )
    client.allow("log.test")
    assert client.get("https://log.test/a", 100) == b"0123456789"
    assert CutOff.calls == 2
    client.close()
    server.shutdown()
    server.server_close()


@pytest.fixture
def site() -> Iterator[Site]:
    s = Site()
    yield s
    s.client.close()
    s.server.shutdown()
    s.server.server_close()


def test_reads_a_page_and_keeps_the_connection(site: Site) -> None:
    site.answers["/a?x=1"] = [(200, {}, b"hello")]
    assert site.client.get("https://log.test/a?x=1", 100) == b"hello"
    assert site.client.get("https://log.test/a?x=1", 100) == b"hello"
    assert len({port for _, port, _ in site.seen}) == 1
    assert site.seen[0][2] == "ct-names-reader/0.1"  # says nothing about who runs it


@pytest.mark.parametrize(
    "url",
    [
        "https://instapay-verify.test/",  # a hit, never an allowed host
        "http://log.test/a",
        "https://log.test:8443/a",
        "https://user@log.test/a",
        "https://log.test.evil.test/a",
        "file:///etc/passwd",
        "https:///a",
        "",
    ],
)
def test_refuses_every_other_address(site: Site, url: str) -> None:
    with pytest.raises(FetchError, match="refused"):
        site.client.get(url, 100)
    assert site.seen == []


def test_an_empty_host_is_never_allowed(site: Site) -> None:
    with pytest.raises(FetchError):
        site.client.allow("")


def test_does_not_follow_redirects(site: Site) -> None:
    site.answers["/a"] = [(302, {"Location": "https://instapay-verify.test/"}, b"")]
    with pytest.raises(FetchError, match="302"):
        site.client.get("https://log.test/a", 100)
    assert len(site.seen) == 1


def test_caps_the_size_before_and_after_unpacking(site: Site) -> None:
    site.answers["/big"] = [(200, {}, b"x" * 5000)]
    site.answers["/bomb"] = [(200, {}, gzip.compress(b"0" * 5_000_000))]
    site.answers["/ok"] = [(200, {}, gzip.compress(b"fine"))]
    with pytest.raises(BadAnswerError):
        site.client.get("https://log.test/big", 1000)
    with pytest.raises(BadAnswerError):
        site.client.get("https://log.test/bomb", 100_000)
    assert site.client.get("https://log.test/ok", 100) == b"fine"  # still works afterwards


def test_waits_and_tries_again(site: Site) -> None:
    site.answers["/a"] = [(503, {}, b""), (429, {"Retry-After": "7"}, b""), (200, {}, b"ok")]
    assert site.client.get("https://log.test/a", 100) == b"ok"
    assert 7.0 in site.sleeps
    assert len(site.seen) == 3


def test_gives_up_when_told_to_wait_too_long_or_past_the_limit(site: Site) -> None:
    site.answers["/a"] = [(429, {"Retry-After": "3600"}, b"")]
    site.answers["/b"] = [(500, {}, b"")]
    with pytest.raises(FetchError, match="429"):
        site.client.get("https://log.test/a", 100)
    assert len(site.seen) == 1
    site.client.deadline = 0.5
    with pytest.raises(FetchError, match="500"):
        site.client.get("https://log.test/b", 100)
    assert len(site.seen) == 2


def test_stops_after_four_tries(site: Site) -> None:
    site.answers["/a"] = [(502, {}, b"")]
    with pytest.raises(FetchError, match="502") as e:
        site.client.get("https://log.test/a", 100)
    assert e.value.status == 502
    assert len(site.seen) == 4


def test_connection_errors_are_reported() -> None:
    def refuse(host: str, timeout: float) -> http.client.HTTPConnection:
        raise ConnectionRefusedError

    client = Client(connect=refuse, sleep=lambda _: None)
    client.allow("log.test")
    with pytest.raises(FetchError, match="ConnectionRefusedError"):
        client.get("https://log.test/a", 100, tries=2)


def test_gap_between_requests(site: Site) -> None:
    site.answers["/a"] = [(200, {}, b"ok")]
    site.client.allow("log.test", gap=20.0)
    site.client.get("https://log.test/a", 100)
    site.client.get("https://log.test/a", 100)
    assert site.sleeps == [20.0]


def test_gunzip_checks_its_input() -> None:
    data = gzip.compress(b"a" * 100)
    assert gunzip(data, 100) == b"a" * 100
    assert gunzip(data + gzip.compress(b"b"), 200) == b"a" * 100 + b"b"
    for bad in (data[:-5], b"\x1f\x8bnot gzip", data + b"junk"):
        with pytest.raises(BadAnswerError):
            gunzip(bad, 1000)
    with pytest.raises(BadAnswerError):
        gunzip(data, 99)


def test_retry_after() -> None:
    now = datetime(2026, 12, 23, 19, 0, 0, tzinfo=UTC)
    assert retry_after("12", now) == 12
    assert retry_after("Wed, 23 Dec 2026 19:00:30 GMT", now) == 30
    assert retry_after("Wed, 23 Dec 2026 19:00:30 UTC", now) == 30  # as Geomys writes it
    assert retry_after("Wed, 23 Dec 2026 18:00:00 GMT", now) == 0
    for odd in (None, "", "soon", "-5", "1e9"):
        assert retry_after(odd, now) in (None, 0)
