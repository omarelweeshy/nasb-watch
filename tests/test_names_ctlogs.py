"""Names and tiles from the logs are untrusted text."""

from __future__ import annotations

import json
import random
import time
from datetime import UTC, datetime

import pytest

from nasb_watch import ctlogs
from nasb_watch.ctlogs import parse_log_list, parse_tile, read_tiles, tile_path
from nasb_watch.names import clean_name, defang, printable, refang
from nasb_watch.web import BadAnswerError, FetchError
from tests.helpers import LOG_URL, FakeClient, line, log_list, tile


@pytest.mark.parametrize(
    ("value", "name"),
    [
        ("Shop.TEST", "shop.test"),
        ("*.shop.test", "shop.test"),
        ("shop.test.", "shop.test"),
        ("_dmarc.shop.test", "_dmarc.shop.test"),
        ("xn--cbeg-ok-rog.test", "xn--cbeg-ok-rog.test"),
    ],
)
def test_clean_name(value: str, name: str) -> None:
    assert clean_name(value) == name


@pytest.mark.parametrize(
    "value",
    [
        None,
        5,
        ["a.test"],
        "",
        "test",
        ".test",
        "a..test",
        "a b.test",
        "a.test/x",
        "a.test\n",
        "a.\x1b[31m.test",
        "a'b.test",
        "=cmd.test",
        "192.0.2.1",
        "caf\u00e9.test",
        "\u202egnp.test",
        "*.*.test",
        "a." * 200 + "test",
        "x" * 64 + ".test",
        "x" * 10_000_000,
    ],
)
def test_odd_names_are_dropped(value: object) -> None:
    cleaned = clean_name(value)
    # A trailing line break is only white space around a good name.
    assert cleaned == ("a.test" if value == "a.test\n" else None)


def test_clean_names_never_hold_anything_dangerous() -> None:
    rng = random.Random(7)  # noqa: S311
    alphabet = "ab1-_.*='\";<>\\/ \t\r\n\x00\x1b\u202e\u0456%$`"
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789.-_")
    weights = [12] * 6 + [1] * (len(alphabet) - 6)
    kept = 0
    for _ in range(20_000):
        text = "".join(rng.choices(alphabet, weights=weights, k=rng.randint(1, 14)))
        name = clean_name(text + ".test")
        if name is not None:
            kept += 1
            assert set(name) <= allowed
            assert name[0] not in "=+-@"
    assert kept > 1000


def test_showing_names() -> None:
    assert defang("a.b.test") == "a[.]b[.]test"
    assert refang("a[.]b[.]test") == "a.b.test"
    assert printable("a\x1b[31mb\u202ec\n") == "a\\x1b[31mb\\u202ec\\n"
    assert printable("\u0641\u0648\u0631\u064a") == "\u0641\u0648\u0631\u064a"


def test_tile_path() -> None:
    assert tile_path(0) == "000"
    assert tile_path(999) == "999"
    assert tile_path(1000) == "x001/000"
    assert tile_path(1234067) == "x001/x234/067"
    assert tile_path(1000000) == "x001/x000/000"


def test_tile_with_normal_and_broken_lines() -> None:
    raw = b"\n".join(
        [
            line("*.shop.test", "shop.test", common="shop.test"),
            line(common="only-common.test"),
            line("ok.test", 7, "bad name.test", common="Some Company Ltd"),
            line("late.test", ms=1_797_000_060_000),
            line("no-time.test", ms="yesterday"),
            line("far.test", ms=10**20),
            b"{not json",
            b"[1, 2]",
            b'"text"',
            b'{"DNS": "string.test"}',
            b'{"DNS": {"a": 1}, "Subject": 5}',
            b"[" * 100_000,
            b"\xff\xfe\x00",
        ]
    )
    t = parse_tile(3, raw)
    assert set(t.names) == {
        "shop.test", "only-common.test", "ok.test", "late.test", "no-time.test", "far.test",
    }  # fmt: skip
    assert t.number == 3
    assert t.odd == 9
    assert t.first == datetime.fromtimestamp(1_797_000_000, UTC)
    assert t.last == datetime.fromtimestamp(1_797_000_060, UTC)


def test_tile_never_holds_more_than_256_entries() -> None:
    assert parse_tile(0, line("a.test") + b"\n" + line("b.test") * 1).entries <= 2
    assert parse_tile(0, b"\n".join([line("a.test")] * 5000)).entries == 256


def test_log_list_keeps_usable_logs_only() -> None:
    doc = json.loads(log_list())
    log = doc["operators"][0]["tiled_logs"][0]
    doc["operators"][0]["tiled_logs"] += [
        {**log, "state": {"qualified": {}}},
        {**log, "state": {"readonly": {}}},
        {**log, "monitoring_url": "http://log.test/x/"},
    ]
    doc["operators"].append({"name": "Old", "logs": [{"url": "https://old.test/"}]})
    logs = parse_log_list(json.dumps(doc).encode())
    assert [x.name for x in logs] == ["Demo Sycamore2027h1"]
    assert ctlogs.current(logs, datetime.now(UTC)) == logs


@pytest.mark.parametrize("raw", [b"", b"[]", b"{}", b'{"operators": 5}', b"[" * 100_000])
def test_broken_log_list(raw: bytes) -> None:
    with pytest.raises(FetchError):
        parse_log_list(raw)


@pytest.mark.parametrize(
    "raw", [b"", b"x", b"log\nabc\nhash\n", b"log\n-5\nh\n", b"log\n" + b"9" * 50 + b"\nh\n"]
)
def test_broken_checkpoint(raw: bytes) -> None:
    client = FakeClient({LOG_URL + "checkpoint": raw})
    client.allow("log.test")
    with pytest.raises(FetchError):
        ctlogs.log_size(client, parse_log_list(log_list())[0])


def test_tiles_come_in_order_and_a_broken_one_is_counted() -> None:
    pages: dict[str, bytes | Exception] = {
        f"{LOG_URL}tile/names/{tile_path(n)}": tile(f"n{n}.test") for n in range(995, 1010)
    }
    pages[f"{LOG_URL}tile/names/{tile_path(1001)}"] = BadAnswerError("too large")
    client = FakeClient(pages)
    client.allow("log.test")
    tiles = list(read_tiles(client, parse_log_list(log_list())[0], 995, 1010))
    assert [t.number for t in tiles] == list(range(995, 1010))
    assert [t.number for t in tiles if t.skipped] == [1001]
    assert tiles[0].names[0] == "n995.test"


def test_reading_stops_at_the_deadline_and_at_an_error() -> None:
    pages = {f"{LOG_URL}tile/names/{tile_path(n)}": tile() for n in range(5)}
    client = FakeClient(pages)
    client.allow("log.test")
    log = parse_log_list(log_list())[0]
    assert list(read_tiles(client, log, 0, 5, deadline=time.monotonic() - 1)) == []
    tiles = read_tiles(client, log, 0, 9)
    assert [next(tiles).number for _ in range(5)] == [0, 1, 2, 3, 4]
    with pytest.raises(FetchError):
        next(tiles)
