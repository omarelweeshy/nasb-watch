"""The local store and the three export formats."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from stix2validator import (  # pyright: ignore[reportMissingTypeStubs]
    ValidationOptions,  # pyright: ignore[reportUnknownVariableType]
    validate_string,  # pyright: ignore[reportUnknownVariableType]
)

from nasb_watch.export import export, to_csv, to_stix
from nasb_watch.score import Hit, check
from nasb_watch.store import MAX_NAMES, Store

SEEN = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def _add(store: Store, *names: str) -> None:
    for name in names:
        hit = check(name)
        assert isinstance(hit, Hit)
        store.add(hit, "Demo log", SEEN)


def _stix_errors(bundle: dict[str, Any]) -> list[str]:
    options = ValidationOptions(version="2.1", silent=True)
    result: Any = validate_string(json.dumps(bundle), options)  # pyright: ignore[reportUnknownVariableType]
    return [] if result.is_valid else [str(e) for e in result.errors]


def test_names_are_grouped_and_the_best_one_sets_the_score(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry.shop.test", "fawry-login-eg.shop.test", "fawry.shop.test")
    (site,) = store.sites()
    assert site.site == "shop.test"
    assert site.names == ("fawry-login-eg.shop.test", "fawry.shop.test")
    assert site.score == 65
    _add(store, "fawry-card.shop.test")
    assert store.sites()[0].score == 65
    store.close()


def test_first_seen_is_the_earliest_and_names_are_capped(tmp_path: Path) -> None:
    store = Store(tmp_path)
    for i in range(MAX_NAMES + 20):
        store.add(Hit(f"fawry{i}.shop.test", "shop.test", "fawry", 30, ("x",)), "Demo", SEEN)
    earlier = datetime(2026, 1, 1, tzinfo=UTC)
    store.add(Hit("fawry0.shop.test", "shop.test", "fawry", 30, ("x",)), "Demo", earlier)
    (site,) = store.sites()
    assert len(site.names) == MAX_NAMES
    assert site.first_seen == earlier
    store.close()


def test_a_new_domain_scores_higher(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "instapay-demo.test", "fawry-login.test")
    store.set_registered("instapay-demo.test", date(2026, 12, 18), "ok")
    store.set_registered("fawry-login.test", date(2015, 1, 1), "ok")
    assert [(s.site, s.score) for s in store.sites()] == [
        ("fawry-login.test", 50),
        ("instapay-demo.test", 50),
    ]
    store.close()


def test_data_survives_and_stays_out_of_git(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    store = Store(folder)
    _add(store, "fawry-login.test")
    run = store.start_run("Demo", 256, 10_000)
    store.move_run(run, 1024)
    assert store.mark("fawry-login.test", "clean", "a test site")
    assert not store.mark("other.test", "clean", "not there")
    store.close()
    store = Store(folder)
    assert store.next_entry("Demo") == 1024
    assert store.next_entry("Other") is None
    (site,) = store.sites(("clean",))
    assert (site.note, site.status) == ("a test site", "clean")
    assert site.reviewed_at is not None
    assert store.sites(("new", "suspicious")) == []
    assert (folder / ".gitignore").read_text(encoding="utf-8") == "*\n"
    store.close()


def test_a_newer_data_file_is_not_touched(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "nasb-watch.sqlite") as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RuntimeError, match="version 99"):
        Store(tmp_path)


def test_only_reviewed_suspicious_sites_are_exported(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-login.test", "instapay-eg.test", "banquemisr-otp.test")
    store.mark("fawry-login.test", "suspicious", "copies the brand")
    store.mark("instapay-eg.test", "clean", "a fan page")
    everything = store.sites()  # export() must drop the other two itself
    paths = export(everything, tmp_path / "out", SEEN)
    assert [p.name for p in paths] == ["nasb-watch.csv", "nasb-watch.json", "nasb-watch.stix.json"]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "fawry-login.test" in text
        assert "instapay-eg.test" not in text
        assert "banquemisr-otp.test" not in text
    store.mark("fawry-login.test", "new", "look again")
    export(store.sites(), tmp_path / "out", SEEN)
    assert all("fawry-login" not in p.read_text(encoding="utf-8") for p in paths)
    store.close()


def test_a_name_found_after_the_review_is_not_exported(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-fan.shop.test")
    store.mark("shop.test", "suspicious", "copies the brand")
    _add(store, "web.fawry.com.shop.test", "innocent-fawry.shop.test")  # nobody looked at these
    (site,) = store.sites()
    assert (site.status, site.score) == ("suspicious", 30)  # as it was reviewed
    assert site.new_names == ("innocent-fawry.shop.test", "web.fawry.com.shop.test")
    paths = export(store.sites(), tmp_path / "out", SEEN)
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "fawry-fan.shop.test" in text
        assert "innocent-fawry" not in text
        assert "web.fawry.com" not in text
    store.mark("shop.test", "suspicious", "all three copy the brand")
    (site,) = store.sites()
    assert (site.new_names, site.score) == ((), 60)
    export(store.sites(), tmp_path / "out", SEEN)
    assert all("web.fawry.com.shop.test" in p.read_text(encoding="utf-8") for p in paths)
    store.close()


def test_a_clean_site_comes_back_when_it_gets_a_worse_name(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-fan.shop.test")
    store.mark("shop.test", "clean", "a fan page")
    _add(store, "fawry-photos.shop.test")  # not worse than what was reviewed
    assert [s.status for s in store.sites()] == ["clean"]
    worse = check("web.fawry.com.shop.test")
    assert isinstance(worse, Hit)
    assert store.add(worse, "Demo log", SEEN)  # counts as one more site to review
    (site,) = store.sites()
    assert (site.status, site.score, site.note) == ("new", 60, "a fan page")
    assert site.reviewed_at is None
    store.close()


def test_an_older_data_file_is_upgraded(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "nasb-watch.sqlite")
    db.executescript(
        """
        CREATE TABLE sites (site TEXT PRIMARY KEY, brand TEXT NOT NULL, score INTEGER NOT NULL,
            reasons TEXT NOT NULL, first_seen TEXT NOT NULL, found_at TEXT NOT NULL,
            updated_at TEXT NOT NULL, registered TEXT, rdap TEXT,
            status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '', reviewed_at TEXT);
        CREATE TABLE names (site TEXT NOT NULL REFERENCES sites (site), name TEXT NOT NULL,
            source TEXT NOT NULL, PRIMARY KEY (site, name)) WITHOUT ROWID;
        CREATE TABLE runs (id INTEGER PRIMARY KEY, log TEXT NOT NULL, started_at TEXT NOT NULL,
            first_entry INTEGER NOT NULL, next_entry INTEGER NOT NULL, log_size INTEGER NOT NULL);
        INSERT INTO sites VALUES ('a.test', 'fawry', 50, '["x"]', '2026-12-20T00:00:00+00:00',
            '2026-12-20T00:00:00+00:00', '2026-12-20T00:00:00+00:00', NULL, NULL, 'suspicious',
            'why', '2026-12-21T00:00:00+00:00');
        INSERT INTO sites VALUES ('b.test', 'fawry', 50, '["x"]', '2026-12-20T00:00:00+00:00',
            '2026-12-20T00:00:00+00:00', '2026-12-20T00:00:00+00:00', NULL, NULL, 'new', '', NULL);
        INSERT INTO names VALUES ('a.test', 'fawry.a.test', 'Demo');
        INSERT INTO names VALUES ('b.test', 'fawry.b.test', 'Demo');
        INSERT INTO runs VALUES (1, 'Demo', '2026-12-20T00:00:00+00:00', 0, 512, 1000);
        PRAGMA user_version = 1;
        """
    )
    db.close()
    for _ in range(2):  # the second time there is nothing left to do
        store = Store(tmp_path)
        assert store.next_entry("Demo") == 512
        assert [(s.site, s.status, s.names, s.new_names) for s in store.sites()] == [
            ("a.test", "suspicious", ("fawry.a.test",), ()),
            ("b.test", "new", ("fawry.b.test",), ()),
        ]
        store.close()


def test_a_second_command_waits_for_a_running_scan(tmp_path: Path) -> None:
    # A scan saves every 10 seconds, so the usual 5 seconds of patience are not enough.
    store = Store(tmp_path)
    assert store.patience >= 15
    store.close()


def test_excel_reads_an_arabic_note(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-login.test")
    store.mark("fawry-login.test", "suspicious", "بيقلد فوري")
    path = export(store.sites(), tmp_path / "out", SEEN)[0]
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")  # without it Excel shows wrong letters
    assert "بيقلد فوري" in path.read_text(encoding="utf-8-sig")
    store.close()


def test_csv_cells_cannot_run_as_formulas(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-login.test")
    for note in ('=HYPERLINK("https://x.test","y")', "+1", "-1", "@SUM(A1)", "\t=1+1", "a\r\n=1"):
        store.mark("fawry-login.test", "suspicious", note)
        text = to_csv(store.sites())
        rows = list(csv.DictReader(io.StringIO(text)))
        assert len(rows) == 1
        assert not any(str(v).lstrip().startswith(("=", "+", "-", "@")) for v in rows[0].values())
    store.close()


def test_stix_is_valid_and_stable(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-login.shop.test", "fawry.shop.test", "xn--cbeg-ok-rog.test")
    for site in ("shop.test", "xn--cbeg-ok-rog.test"):
        store.mark(site, "suspicious", "Copies the brand's name. \"quoted\" ' and \\ too")
    bundle = to_stix(store.sites())
    assert _stix_errors(bundle) == []
    assert bundle == to_stix(store.sites())
    patterns = {o["pattern"] for o in bundle["objects"]}
    # The names seen, not the whole of shop.test, which may belong to someone else.
    assert (
        "[domain-name:value = 'fawry-login.shop.test' OR domain-name:value = 'fawry.shop.test']"
        in patterns
    )
    assert all(o["indicator_types"] == ["anomalous-activity"] for o in bundle["objects"])
    assert all(o["created"] <= o["modified"] for o in bundle["objects"])
    store.close()


def test_empty_stix_bundle_is_valid() -> None:
    bundle = to_stix([])
    assert "objects" not in bundle
    assert _stix_errors(bundle) == []


def test_the_validator_would_notice(tmp_path: Path) -> None:
    store = Store(tmp_path)
    _add(store, "fawry-login.test")
    bundle = to_stix(store.sites())
    bundle["objects"][0]["pattern"] = "[domain-name:value = ]"
    assert _stix_errors(bundle) != []
    store.close()
