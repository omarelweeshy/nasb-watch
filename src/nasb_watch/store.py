"""Hits and scan positions in one local SQLite file."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from nasb_watch.score import Hit, age_points, check

Status = Literal["new", "suspicious", "clean"]
MAX_NAMES = 200  # names kept per site
PATIENCE = 30.0  # seconds to wait for another command: a scan saves every 10 seconds
_VERSION = 2
_SCHEMA = """
CREATE TABLE sites (
    site TEXT PRIMARY KEY,
    brand TEXT NOT NULL,
    score INTEGER NOT NULL,
    reasons TEXT NOT NULL,      -- JSON list
    first_seen TEXT NOT NULL,   -- first certificate, by the log's clock
    found_at TEXT NOT NULL,     -- when this tool first saw it
    updated_at TEXT NOT NULL,
    registered TEXT,            -- date from RDAP
    rdap TEXT,                  -- what the RDAP lookup said; NULL if not asked yet
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'suspicious', 'clean')),
    note TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT
);
CREATE TABLE names (
    site TEXT NOT NULL REFERENCES sites (site),
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    reviewed INTEGER NOT NULL DEFAULT 0,  -- was it in the list when a person decided?
    PRIMARY KEY (site, name)
) WITHOUT ROWID;
CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    log TEXT NOT NULL,
    started_at TEXT NOT NULL,
    first_entry INTEGER NOT NULL,
    next_entry INTEGER NOT NULL,
    log_size INTEGER NOT NULL
);
CREATE INDEX runs_log ON runs (log, next_entry);
"""
_FROM_1 = """
ALTER TABLE names ADD COLUMN reviewed INTEGER NOT NULL DEFAULT 0;
UPDATE names SET reviewed = 1
    WHERE site IN (SELECT site FROM sites WHERE reviewed_at IS NOT NULL);
"""


@dataclass(frozen=True, slots=True)
class Site:
    site: str
    brand: str
    score: int
    reasons: tuple[str, ...]
    first_seen: datetime
    found_at: datetime
    updated_at: datetime
    registered: date | None
    rdap: str | None
    status: Status
    note: str
    reviewed_at: datetime | None
    names: tuple[str, ...]
    new_names: tuple[str, ...]  # found after the review, so nobody has looked at them

    @property
    def reviewed_names(self) -> tuple[str, ...]:
        return tuple(n for n in self.names if n not in self.new_names)


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


class Store:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        ignore = folder / ".gitignore"
        if not ignore.exists():  # keeps the data out of any git repository it lands in
            ignore.write_text("*\n", encoding="utf-8")
        self.patience = PATIENCE
        self._db = sqlite3.connect(folder / "nasb-watch.sqlite", timeout=self.patience)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self._db.executescript(f"BEGIN;{_SCHEMA}PRAGMA user_version = {_VERSION};COMMIT;")
        elif version == 1:
            self._db.executescript(f"BEGIN;{_FROM_1}PRAGMA user_version = {_VERSION};COMMIT;")
        elif version != _VERSION:
            raise RuntimeError(f"the data file has version {version}, expected {_VERSION}")

    def close(self) -> None:
        self._db.close()

    def commit(self) -> None:
        self._db.commit()

    # Scan positions

    def next_entry(self, log: str) -> int | None:
        row = self._db.execute("SELECT max(next_entry) FROM runs WHERE log = ?", (log,)).fetchone()
        return row[0]

    def start_run(self, log: str, first_entry: int, log_size: int) -> int:
        cur = self._db.execute(
            "INSERT INTO runs (log, started_at, first_entry, next_entry, log_size)"
            " VALUES (?, ?, ?, ?, ?)",
            (log, _now().isoformat(), first_entry, first_entry, log_size),
        )
        self._db.commit()
        return cur.lastrowid or 0

    def move_run(self, run: int, next_entry: int) -> None:
        self._db.execute("UPDATE runs SET next_entry = ? WHERE id = ?", (next_entry, run))

    # Hits

    def add(self, hit: Hit, source: str, seen: datetime | None) -> bool:
        """Save a hit under its site. True if a person now has one more site to review.

        The name with the highest score speaks for its site. After a review that needs care:
        a clean site goes back to the list when it gets a worse name than the reviewer saw, and a
        suspicious one keeps the score it was reviewed with."""
        now = _now()
        seen_text = (seen or now).replace(microsecond=0).isoformat()
        reasons = json.dumps(hit.reasons)
        new = self._db.execute(
            "INSERT INTO sites (site, brand, score, reasons, first_seen, found_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (hit.site, hit.brand, hit.score, reasons, seen_text, now.isoformat(), now.isoformat()),
        ).rowcount
        back = self._db.execute(
            "UPDATE sites SET status = 'new', reviewed_at = NULL"
            " WHERE site = ? AND score < ? AND status = 'clean'",
            (hit.site, hit.score),
        ).rowcount
        self._db.execute(
            "UPDATE sites SET brand = ?, score = ?, reasons = ?"
            " WHERE site = ? AND score < ? AND status = 'new'",
            (hit.brand, hit.score, reasons, hit.site, hit.score),
        )
        self._db.execute(
            "UPDATE sites SET first_seen = ? WHERE site = ? AND first_seen > ?",
            (seen_text, hit.site, seen_text),
        )
        added = self._db.execute(
            "INSERT INTO names (site, name, source) SELECT ?, ?, ?"
            " WHERE (SELECT count(*) FROM names WHERE site = ?) < ? ON CONFLICT DO NOTHING",
            (hit.site, hit.name, source, hit.site, MAX_NAMES),
        ).rowcount
        if added:
            self._touch(hit.site, now)
        return bool(new or back)

    def _touch(self, site: str, now: datetime) -> None:
        self._db.execute("UPDATE sites SET updated_at = ? WHERE site = ?", (now.isoformat(), site))

    def set_registered(self, site: str, registered: date | None, result: str) -> None:
        self._db.execute(
            "UPDATE sites SET registered = ?, rdap = ? WHERE site = ?",
            (registered.isoformat() if registered else None, result, site),
        )
        self._touch(site, _now())
        self._db.commit()

    def find(self, name: str) -> str | None:
        """The site that a listed name belongs to. A site finds itself."""
        row = self._db.execute(
            "SELECT site FROM sites WHERE site = ? UNION SELECT site FROM names WHERE name = ?",
            (name, name),
        ).fetchone()
        return row[0] if row else None

    def mark(self, site: str, status: Status, note: str) -> bool:
        """Record a decision about everything that is listed for a site now."""
        now = _now()
        fresh = self._db.execute(
            "SELECT name FROM names WHERE site = ? AND reviewed = 0", (site,)
        ).fetchall()
        for hit in (check(row["name"]) for row in fresh):
            if isinstance(hit, Hit):  # names that came after an earlier review count from now on
                self._db.execute(
                    "UPDATE sites SET brand = ?, score = ?, reasons = ?"
                    " WHERE site = ? AND score < ?",
                    (hit.brand, hit.score, json.dumps(hit.reasons), site, hit.score),
                )
        self._db.execute("UPDATE names SET reviewed = 1 WHERE site = ?", (site,))
        done = self._db.execute(
            "UPDATE sites SET status = ?, note = ?, reviewed_at = ? WHERE site = ?",
            (status, note, now.isoformat() if status != "new" else None, site),
        ).rowcount
        self._touch(site, now)
        self._db.commit()
        return bool(done)

    def sites(self, statuses: Iterable[Status] = ("new", "suspicious", "clean")) -> list[Site]:
        """Highest score first. The score includes the points for a new domain."""
        wanted = set(statuses)
        names: dict[str, list[tuple[str, bool]]] = {}
        for row in self._db.execute("SELECT site, name, reviewed FROM names ORDER BY site, name"):
            names.setdefault(row["site"], []).append((row["name"], bool(row["reviewed"])))
        found = [
            _site(row, names.get(row["site"], []))
            for row in self._db.execute("SELECT * FROM sites")
            if row["status"] in wanted
        ]
        return sorted(found, key=lambda s: (-s.score, s.site))


def _site(row: Any, names: list[tuple[str, bool]]) -> Site:
    first_seen = datetime.fromisoformat(row["first_seen"])
    registered = date.fromisoformat(row["registered"]) if row["registered"] else None
    score: int = row["score"]
    reasons: tuple[str, ...] = tuple(json.loads(row["reasons"]))
    if (extra := age_points(registered, first_seen.date())) is not None:
        score += extra[0]
        reasons = (*reasons, extra[1])
    return Site(
        site=row["site"],
        brand=row["brand"],
        score=score,
        reasons=reasons,
        first_seen=first_seen,
        found_at=datetime.fromisoformat(row["found_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        registered=registered,
        rdap=row["rdap"],
        status=row["status"],
        note=row["note"],
        reviewed_at=datetime.fromisoformat(row["reviewed_at"]) if row["reviewed_at"] else None,
        names=tuple(name for name, _ in names),
        new_names=tuple(n for n, reviewed in names if row["reviewed_at"] and not reviewed),
    )
