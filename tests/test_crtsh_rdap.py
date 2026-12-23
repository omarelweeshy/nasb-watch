from __future__ import annotations

import json
from datetime import UTC, date, datetime

import pytest

from nasb_watch import crtsh, rdap
from nasb_watch.web import FetchError
from tests.helpers import FakeClient


def _rows(*cells: tuple[object, object]) -> bytes:
    return json.dumps([{"name_value": n, "entry_timestamp": t} for n, t in cells]).encode()


def test_crtsh_answer() -> None:
    raw = _rows(
        ("fawry.com\nwww.fawry.com", "2026-12-01T10:00:00.5"),
        ("*.fawry-login.test\nbad name", "2026-12-05T10:00:00"),
        ("fawry-login.test", "2026-12-03T10:00:00"),
        ("fawry-x.test", "last week"),
        (None, None),
    )
    found = crtsh.parse_answer("fawry", raw)
    assert found.complete is True
    assert found.names["fawry-login.test"] == datetime(2026, 12, 3, 10, tzinfo=UTC)
    assert found.names["fawry-x.test"] is None
    assert set(found.names) == {"fawry.com", "www.fawry.com", "fawry-login.test", "fawry-x.test"}


def test_the_start_date_stands_in_for_a_missing_log_time() -> None:
    row = {"name_value": "fawry-x.test", "not_before": "2026-11-02T00:00:00"}
    found = crtsh.parse_answer("fawry", json.dumps([row]).encode())
    assert found.names == {"fawry-x.test": datetime(2026, 11, 2, tzinfo=UTC)}


def test_an_answer_without_the_real_site_is_not_complete() -> None:
    assert crtsh.parse_answer("fawry", b"[]").complete is False
    assert crtsh.parse_answer("fawry", _rows(("fawry-x.test", None))).complete is False
    assert crtsh.parse_answer("vodafonecash", b"[]").complete is None


@pytest.mark.parametrize("raw", [b"", b"<html>busy</html>", b'{"a": 1}', b"[" * 100_000])
def test_broken_crtsh_answers(raw: bytes) -> None:
    with pytest.raises(FetchError):
        crtsh.parse_answer("fawry", raw)


def test_odd_crtsh_rows_are_ignored() -> None:
    assert crtsh.parse_answer("fawry", b'[1, "x", null, [], {}]').names == {}


@pytest.mark.parametrize("word", ["", "abc", "a b c d", "x%25&q=", "fawry/../", "FAWRY", "-abcd"])
def test_search_words_are_checked(word: str) -> None:
    client = FakeClient({})
    with pytest.raises(FetchError, match="search word"):
        crtsh.search(client, word)
    assert client.asked == []


BOOT = json.dumps(
    {"services": [[["test"], ["http://a.test/", "https://rdap.test/v1"]], [["old"], ["http://x/"]]]}
).encode()


def _rdap(*events: object) -> bytes:
    return json.dumps({"events": list(events)}).encode()


def test_rdap_lookup() -> None:
    base = "https://rdap.test/v1/domain/"
    client = FakeClient(
        {
            rdap.BOOTSTRAP_URL: BOOT,
            base + "fawry-login.test": _rdap(
                {"eventAction": "last changed", "eventDate": "2026-12-20T00:00:00Z"},
                {"eventAction": "registration", "eventDate": "2026-12-18T09:30:00Z"},
            ),
            base + "no-date.test": _rdap(),
            base + "busy.test": FetchError("answered 503", 503),
        }
    )
    registry = rdap.Registry(client)
    assert registry.lookup("fawry-login.test") == (date(2026, 12, 18), "ok")
    assert registry.lookup("no-date.test") == (None, "no date in the answer")
    assert registry.lookup("gone.test") == (None, "not found in the registry")
    assert registry.lookup("shop.old") == (None, "no RDAP service for this ending")
    with pytest.raises(FetchError):
        registry.lookup("busy.test")
    assert not any(u.startswith("https://fawry-login") for u in client.asked)


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"[]",
        b"5",
        b'{"events": 5}',
        b'{"events": [5]}',
        b'{"events": [{"eventAction": "registration"}]}',
        b'{"events": [{"eventAction": "registration", "eventDate": "soon"}]}',
        b'{"events": [{"eventAction": "registration", "eventDate": 5}]}',
    ],
)
def test_broken_rdap_answers(raw: bytes) -> None:
    assert rdap.registered_on(raw) is None


@pytest.mark.parametrize("raw", [b"", b"{}", b'{"services": [1]}', b'{"services": [[["a"], [5]]]}'])
def test_broken_rdap_list(raw: bytes) -> None:
    with pytest.raises(FetchError):
        rdap.parse_bootstrap(raw)
