"""The commands from start to end, with canned pages."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from nasb_watch import crtsh, rdap
from nasb_watch.cli import main
from nasb_watch.ctlogs import tile_path
from nasb_watch.web import FetchError
from tests.helpers import LOG_LIST, LOG_URL, FakeClient, log_list, tile

HITS = (
    "web.vodafone.com.eg.shop.test",
    "instapay-login-eg.test",
    "login.vodafone.co.uk",
    "cbe.test",
)


def _client(tiles: int = 10, *, extra: int = 0) -> FakeClient:
    """A log with `tiles` full tiles plus a part of one more. The hits are in the last tile."""
    pages: dict[str, bytes | Exception] = {
        LOG_LIST: log_list(),
        LOG_URL + "checkpoint": f"log.test/2027h1\n{tiles * 256 + extra}\nhash=\n".encode(),
    }
    for n in range(tiles):
        pages[f"{LOG_URL}tile/names/{tile_path(n)}"] = tile(*(HITS if n == tiles - 1 else ()))
    return FakeClient(pages)


def _tiles_asked(client: FakeClient) -> list[int]:
    return [int(u[-3:]) for u in client.asked if "/tile/names/" in u]


def test_scan_review_mark_export(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = ["--data", str(tmp_path / "d")]
    client = _client(extra=17)
    assert main([*data, "scan", "--tiles", "3"], client) == 0
    assert sorted(_tiles_asked(client)) == [7, 8, 9]  # the newest full tiles only
    out = capsys.readouterr().out
    assert "Read 768 entries in 3 tiles" in out
    assert "29.8021% of the whole log" in out
    assert "2 hits, 2 new sites" in out
    assert "Skipped 1 from known owners and 1 with only a short brand name" in out

    assert main([*data, "review"], _client()) == 0
    out = capsys.readouterr().out
    assert out.index("instapay-login-eg[.]test") < out.index("shop[.]test")
    assert "instapay-login-eg.test" not in out  # never as a link
    assert "2 of 2 sites with status new" in out

    assert main([*data, "mark", "shop[.]test", "suspicious", "--note", "wears a real name"]) == 0
    assert main([*data, "mark", "instapay-login-eg.test", "clean", "--note", "my own test"]) == 0
    assert main([*data, "export"]) == 0
    assert (
        "Written: 1 reviewed and suspicious. Left out: 0 not reviewed." in capsys.readouterr().out
    )
    doc = json.loads((tmp_path / "d/export/nasb-watch.json").read_text(encoding="utf-8"))
    assert [s["site"] for s in doc["sites"]] == ["shop.test"]


def test_scan_goes_on_where_it_stopped(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = ["--data", str(tmp_path)]
    assert main([*data, "scan", "--tiles", "5"], _client(10)) == 0
    client = _client(12)
    assert main([*data, "scan", "--tiles", "5"], client) == 0
    assert sorted(_tiles_asked(client)) == [10, 11]
    client = _client(12)
    assert main([*data, "scan", "--tiles", "5"], client) == 0
    assert _tiles_asked(client) == []
    capsys.readouterr()
    client = _client(100)
    assert main([*data, "scan", "--tiles", "5"], client) == 0
    assert sorted(_tiles_asked(client)) == [95, 96, 97, 98, 99]
    out = capsys.readouterr().out
    assert "grew by 22,528 entries. 21,248 of them were skipped" in out


def test_a_failing_tile_ends_the_scan_but_keeps_the_place(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data", str(tmp_path)]
    client = _client(10)
    client.pages[f"{LOG_URL}tile/names/008"] = FetchError("log.test answered 429", 429)
    assert main([*data, "scan", "--tiles", "4"], client) == 0
    done = capsys.readouterr()
    assert "answered 429" in done.err
    assert "2 tiles were not read" in done.out
    client = _client(10)
    assert main([*data, "scan", "--tiles", "4"], client) == 0
    assert sorted(_tiles_asked(client)) == [8, 9]


def test_a_log_without_names_tiles(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    client = _client(3)
    client.pages = {k: v for k, v in client.pages.items() if "/tile/" not in k}
    assert main(["--data", str(tmp_path), "scan"], client) == 1
    assert "no names tiles" in capsys.readouterr().err


def test_choosing_a_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = ["--data", str(tmp_path)]
    assert main([*data, "scan", "--log", "nothing"], _client()) == 1
    assert main([*data, "scan", "--log", "demo"], _client()) == 0
    capsys.readouterr()
    assert main([*data, "logs"], _client()) == 0
    assert "* Demo Sycamore2027h1" in capsys.readouterr().out


def test_no_network_is_a_clean_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    client = FakeClient({LOG_LIST: FetchError("www.gstatic.com: gaierror")})
    assert main(["--data", str(tmp_path), "scan"], client) == 1
    assert "gaierror" in capsys.readouterr().err


def test_search_and_enrich(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = ["--data", str(tmp_path)]
    url = "https://crt.sh/?q=%25{}%25&output=json&exclude=expired"
    row = {"name_value": "fawry.com\nfawry-login.test", "entry_timestamp": "2026-12-20T00:00:00"}
    client = FakeClient(
        {
            url.format("fawry"): json.dumps([row]).encode(),
            url.format("instapay"): b"[]",
            url.format("cibeg"): FetchError("crt.sh answered 502", 502),
        }
    )
    assert main([*data, "search", "fawry", "instapay", "cibeg"], client) == 0
    done = capsys.readouterr()
    assert "fawry: certificates 1, names 2.\n" in done.out
    assert "instapay: certificates 0, names 0. The brand's own site is missing" in done.out
    assert "cibeg: failed" in done.err
    assert main([*data, "search", "instapay"], client) == 1

    boot = json.dumps({"services": [[["test"], ["https://rdap.test/"]]]}).encode()
    event = {"eventAction": "registration", "eventDate": "2026-12-19T00:00:00Z"}
    client = FakeClient(
        {
            rdap.BOOTSTRAP_URL: boot,
            "https://rdap.test/domain/fawry-login.test": json.dumps({"events": [event]}).encode(),
        }
    )
    assert main([*data, "enrich"], client) == 0
    assert "1 date found" in capsys.readouterr().out
    assert main([*data, "review"]) == 0
    out = capsys.readouterr().out
    assert "score 70 (high)" in out
    assert "registered 1 day before the certificate" in out
    assert main([*data, "enrich"], client) == 0
    assert "Nothing to look up" in capsys.readouterr().out


def test_the_example_runs_without_the_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    example = Path(__file__).parent.parent / "examples/names.txt"
    names = [x for x in example.read_text(encoding="utf-8").splitlines() if x[:1] not in ("#", "")]
    assert all(x.endswith(".test") for x in names if " " not in x)
    data = ["--data", str(tmp_path)]
    client = FakeClient({})
    assert main([*data, "check", str(example)], client) == 0
    out = capsys.readouterr().out
    assert "Checked 18 different names: 12 hits, 11 new sites" in out
    assert "2 with only a short brand name" in out
    assert "Not usable: 1 lines" in out
    mark = ["mark", "instapay-login-eg.test", "suspicious", "--note", "an invented name"]
    assert main([*data, *mark], client) == 0
    assert main([*data, "export"], client) == 0
    assert "Written: 1 reviewed and suspicious. Left out: 10" in capsys.readouterr().out
    assert client.asked == []
    assert main([*data, "check", str(tmp_path / "missing.txt")], client) == 1
    assert "Can't read" in capsys.readouterr().err


def _checked(tmp_path: Path, *names: str) -> list[str]:
    """A data folder that already holds these names."""
    file = tmp_path / "names.txt"
    file.write_text("\n".join(names), encoding="utf-8")
    data = ["--data", str(tmp_path / "d")]
    assert main([*data, "check", str(file)], FakeClient({})) == 0
    return data


def test_cyrillic_names_print_on_an_old_code_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _checked(tmp_path, "xn--cbeg-ok-rog.test")
    raw = io.BytesIO()  # what Windows gives a program whose output is redirected
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    assert main([*data, "review"]) == 0
    sys.stdout.flush()
    assert "c\u0456beg-ok[.]test" in raw.getvalue().decode("utf-8")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])  # Notepad and PowerShell
def test_names_files_from_windows_programs(
    encoding: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "names.txt"
    file.write_bytes("fawry-login.test\r\n# a comment\r\n".encode(encoding))
    assert main(["--data", str(tmp_path / "d"), "check", str(file)], FakeClient({})) == 0
    out = capsys.readouterr().out
    assert "Checked 1 different names: 1 hits" in out
    assert "Not usable" not in out


def test_review_and_mark_take_any_listed_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _checked(tmp_path, *(f"fawry-{i}.shop.test" for i in range(9)), "instapay-x.test")
    capsys.readouterr()
    assert main([*data, "review", "fawry-3[.]shop[.]test"]) == 0
    out = capsys.readouterr().out
    assert all(f"fawry-{i}[.]shop[.]test" in out for i in range(9))  # every name of one site
    assert "instapay" not in out
    assert main([*data, "mark", "fawry-3[.]shop[.]test", "clean", "--note", "a fan page"]) == 0
    assert "shop[.]test is now clean" in capsys.readouterr().out
    assert main([*data, "review", "nothing.test"]) == 1
    assert "not in the list" in capsys.readouterr().err


def test_new_names_of_a_reviewed_site_are_announced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _checked(tmp_path, "fawry-fan.shop.test")
    assert main([*data, "mark", "shop.test", "suspicious", "--note", "copies it"]) == 0
    _checked(tmp_path, "fawry-other.shop.test")
    capsys.readouterr()
    assert main([*data, "review"]) == 0
    assert "1 reviewed site has new names" in capsys.readouterr().out
    assert main([*data, "review", "--status", "suspicious"]) == 0
    assert "New since your review: fawry-other[.]shop[.]test" in capsys.readouterr().out
    assert main([*data, "export"]) == 0
    assert "1 name found after the review" in capsys.readouterr().out


def test_problems_with_the_data_folder_are_explained(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "nasb-watch.sqlite").write_text("not a database" * 100, encoding="utf-8")
    assert main(["--data", str(tmp_path), "review"]) == 1
    assert "not a database" in capsys.readouterr().err
    (tmp_path / "file").write_text("x", encoding="utf-8")
    assert main(["--data", str(tmp_path / "file"), "review"]) == 1
    assert capsys.readouterr().err != ""

    data = _checked(tmp_path, "fawry-login.test")

    def open_in_excel(self: Path, *_: object, **__: object) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "write_text", open_in_excel)
    assert main([*data, "export"]) == 1
    err = capsys.readouterr().err
    assert "nasb-watch.csv" in err
    assert "another program" in err


def test_default_search_words_are_valid() -> None:
    client = FakeClient({})
    for word in crtsh.WORDS:
        with pytest.raises(FetchError, match="404"):
            crtsh.search(client, word)


def test_mark_needs_a_known_site_and_a_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data", str(tmp_path)]
    assert main([*data, "scan"], _client()) == 0
    assert main([*data, "mark", "other.test", "clean", "--note", "x"]) == 1
    assert main([*data, "mark", "shop.test", "clean", "--note", "  "]) == 1
    assert main([*data, "mark", "'; DROP TABLE sites; --", "clean", "--note", "x"]) == 1
    capsys.readouterr()
    assert main([*data, "mark", "shop.test", "suspicious", "--note", "red \x1b[31m text"]) == 0
    assert main([*data, "review", "--status", "suspicious"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "red \\x1b[31m text" in out
