"""Command line: logs, scan, search, check, enrich, review, mark, export."""

from __future__ import annotations

import argparse
import codecs
import io
import os
import sqlite3
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from egy_ioc import analyze_host
from egy_ioc.brands import BRANDS_BY_ID

from nasb_watch import crtsh, ctlogs
from nasb_watch.export import export
from nasb_watch.names import clean_name, defang, printable, refang
from nasb_watch.rdap import Registry
from nasb_watch.score import Hit, check, level
from nasb_watch.store import MAX_NAMES, Site, Store
from nasb_watch.web import Client, FetchError

_SEEN_LIMIT = 500_000  # names remembered in one run, to skip repeats


def _say(text: str = "") -> None:
    print(printable(text) if text else "")


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _warn(text: str) -> None:
    print(printable(text), file=sys.stderr)


def _span(delta: timedelta) -> str:
    minutes = delta.total_seconds() / 60
    return f"{minutes / 60:.1f} hours" if minutes >= 120 else f"{minutes:.1f} minutes"


class _Checker:
    """Checks names once each and saves the hits."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._seen: set[str] = set()
        self.names = 0
        self.count: Counter[str] = Counter()
        self.new_sites = 0

    def add(self, name: str, source: str, seen: datetime | None) -> None:
        if name in self._seen:
            return
        if len(self._seen) >= _SEEN_LIMIT:
            self._seen.clear()
        self._seen.add(name)
        self.names += 1
        result = check(name)
        if isinstance(result, Hit):
            self.count["hit"] += 1
            self.new_sites += self._store.add(result, source, seen)
        elif result is not None:
            self.count[result] += 1

    def report(self) -> str:
        c = self.count
        return (
            f"Checked {self.names:,} different names: {c['hit']:,} hits, {self.new_sites:,} new"
            f" sites to review. Skipped {c['known']:,} from known owners and {c['weak']:,} with"
            " only a short brand name."
        )


def _pick_logs(logs: list[ctlogs.Log], wanted: list[str]) -> list[ctlogs.Log]:
    """Logs whose name contains one of the words. Without words: Let's Encrypt's Sycamore."""
    now = datetime.now(UTC)
    if not wanted:
        return [x for x in ctlogs.current(logs, now) if "sycamore" in x.name.lower()]
    exact = [x for x in logs if any(w.lower() == x.name.lower() for w in wanted)]
    return exact or [
        x for x in ctlogs.current(logs, now) if any(w.lower() in x.name.lower() for w in wanted)
    ]


def cmd_logs(client: Client, store: Store) -> int:
    logs = ctlogs.fetch_logs(client)
    taking = {x.name for x in ctlogs.current(logs, datetime.now(UTC))}
    _say("Logs marked with * take a 90-day certificate issued today.")
    for log in logs:
        place = store.next_entry(log.name)
        read = f"read up to entry {place:,}" if place is not None else ""
        _say(f"{'*' if log.name in taking else ' '} {log.name:<34}{read}")
    return 0


def _scan_log(
    client: Client, store: Store, log: ctlogs.Log, args: argparse.Namespace, deadline: float
) -> bool:
    size = ctlogs.log_size(client, log)
    stop = size // ctlogs.TILE
    newest = max(0, stop - args.tiles)
    before = store.next_entry(log.name)
    first = newest if before is None else max(newest, before // ctlogs.TILE)
    _say(f"{log.name}: {size:,} entries")
    if first >= stop:
        _say("  Nothing new since the last run.")
        return True
    run = store.start_run(log.name, first * ctlogs.TILE, size)
    checker = _Checker(store)
    entries = odd = skipped = tiles = 0
    times: list[datetime] = []
    began = shown = time.monotonic()
    problem: FetchError | None = None
    try:
        for tile in ctlogs.read_tiles(client, log, first, stop, args.connections, deadline):
            for name in tile.names:
                checker.add(name, log.name, tile.first)
            tiles += 1
            entries += tile.entries
            odd += tile.odd
            skipped += tile.skipped
            times += [t for t in (tile.first, tile.last) if t]
            store.move_run(run, (tile.number + 1) * ctlogs.TILE)
            if time.monotonic() - shown > 10:
                shown = time.monotonic()
                store.commit()
                _warn(f"  {tiles:,} of {stop - first:,} tiles, {checker.count['hit']} hits")
    except FetchError as e:
        problem = e
    finally:
        store.commit()
    took = time.monotonic() - began
    if problem is not None:
        if problem.status == 404 and not tiles:
            _warn("  This log has no names tiles, so it can't be read here.")
            return False
        _warn(f"  Stopped early: {problem}")
    _say(
        f"  Read {entries:,} entries in {tiles:,} tiles, {took:.0f} s:"
        f" {entries / size:.4%} of the whole log."
    )
    if times and (covered := max(times) - min(times)) > timedelta(0) and entries:
        per_day = entries / (covered / timedelta(days=1))
        _say(
            f"  They cover {_span(covered)} of log time. At that pace the log grows by about"
            f" {per_day / 1e6:.1f} million entries a day, so this is about"
            f" {entries / per_day:.1%} of one day."
        )
    if before is not None:
        grew, missed = size - before, first * ctlogs.TILE - before
        _say(
            f"  Since the last run the log grew by {grew:,} entries. {missed:,} of them were"
            " skipped to stay near the newest."
        )
    if (left := stop - first - tiles) > 0:
        _say(f"  {left:,} tiles were not read before the limit.")
    if skipped or odd:
        _say(f"  Not usable: {skipped:,} tiles, {odd:,} lines or odd names.")
    _say(f"  {checker.report()}")
    return tiles > 0


def cmd_scan(client: Client, store: Store, args: argparse.Namespace) -> int:
    logs = _pick_logs(ctlogs.fetch_logs(client), args.log)
    if not logs:
        _warn("No usable log has that name. `nasb-watch logs` lists them.")
        return 1
    deadline = time.monotonic() + args.minutes * 60
    client.deadline = deadline
    good = 0
    for log in logs:
        try:
            good += _scan_log(client, store, log, args, deadline)
        except FetchError as e:
            _warn(f"{log.name}: {e}")
    return 0 if good else 1


def cmd_search(client: Client, store: Store, args: argparse.Namespace) -> int:
    good = 0
    checker = _Checker(store)
    for word in args.words or crtsh.WORDS:
        try:
            found = crtsh.search(client, word)
        except FetchError as e:
            _warn(f"{word}: failed. {e}")
            continue
        for name, when in found.names.items():
            checker.add(name, "crt.sh", when)
        store.commit()
        good += found.complete is not False
        doubt = {
            True: "",
            None: "" if found.rows else " An empty answer can also mean that crt.sh was busy.",
            False: " The brand's own site is missing, so this answer is not complete.",
        }[found.complete]
        _say(f"{word}: certificates {found.rows:,}, names {len(found.names):,}.{doubt}")
    _say(checker.report())
    return 0 if good else 1


def _encoding(file: Path) -> str:
    """Notepad can start a file with a UTF-8 mark, and Windows PowerShell writes UTF-16."""
    with file.open("rb") as f:
        start = f.read(2)
    return "utf-16" if start in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE) else "utf-8-sig"


def cmd_check(store: Store, args: argparse.Namespace) -> int:
    """Names from a file, one on each line. Uses no network."""
    checker = _Checker(store)
    odd = 0
    try:
        with args.file.open(encoding=_encoding(args.file), errors="replace") as lines:
            for line in lines:
                if not line.strip() or line.startswith("#"):
                    continue
                name = clean_name(line)
                if name is None:
                    odd += 1
                else:
                    checker.add(name, "file", None)
    except OSError as e:
        _warn(f"Can't read {args.file}: {e.strerror}")
        return 1
    finally:
        store.commit()
    _say(checker.report())
    if odd:
        _say(f"Not usable: {odd:,} lines that are not host names.")
    return 0


def cmd_enrich(client: Client, store: Store, args: argparse.Namespace) -> int:
    todo = [s for s in store.sites(("new", "suspicious")) if s.rdap is None][: args.limit]
    if not todo:
        _say("Nothing to look up.")
        return 0
    registry = Registry(client)
    results: Counter[str] = Counter()
    for s in todo:
        info = analyze_host(s.site)
        if info is not None and info.free_hosting:
            store.set_registered(s.site, None, "on a free host")
            results["on a free host"] += 1
            continue
        try:
            when, result = registry.lookup(s.site)
        except FetchError as e:
            _warn(f"{defang(s.site)}: {e}")
            results["failed, will be asked again"] += 1
            continue
        store.set_registered(s.site, when, result)
        results["date found" if when else result] += 1
    for result, n in results.most_common():
        _say(f"{n:,} {result}")
    return 0


def _show(s: Site, most: int = 5) -> None:
    brand = BRANDS_BY_ID[s.brand].name
    _say(f"{defang(s.site)}  score {s.score} ({level(s.score)}), {brand}, {s.status}")
    _say(f"  Why: {'; '.join(s.reasons)}")
    shown: list[str] = []
    known = s.reviewed_names
    for name in known[:most]:
        info = analyze_host(name)
        other = f" ({info.unicode_host})" if info is not None and info.punycode else ""
        shown.append(defang(name) + defang(other))
    more = f", and {len(known) - most} more" if len(known) > most else ""
    _say(f"  Names: {', '.join(shown)}{more}")
    if s.new_names:
        _say(f"  New since your review: {', '.join(map(defang, s.new_names))}")
    born = s.registered.isoformat() if s.registered else s.rdap or "not looked up"
    _say(f"  First seen: {s.first_seen:%Y-%m-%d}. Registered: {born}")
    if s.note:
        _say(f"  {'Note' if s.reviewed_at else 'Earlier note'}: {s.note}")


def cmd_review(store: Store, args: argparse.Namespace) -> int:
    if args.site:
        name = clean_name(refang(args.site))
        site = store.find(name) if name else None
        if site is None:
            _warn("That name is not in the list.")
            return 1
        _show(next(s for s in store.sites() if s.site == site), most=MAX_NAMES)
        return 0
    found = [s for s in store.sites((args.status,)) if s.score >= args.min_score]
    for s in found[: args.limit]:
        _show(s)
        _say()
    _say(f"{min(len(found), args.limit)} of {len(found)} sites with status {args.status}.")
    if args.status == "new" and found:
        _say("Don't open these sites. Decide with:")
        _say('  nasb-watch mark <site> suspicious|clean --note "why"')
        _say("See every name of one site with: nasb-watch review <site>")
    if args.status == "new" and (n := sum(bool(s.new_names) for s in store.sites(("suspicious",)))):
        _say(f"{_plural(n, 'reviewed site has', 'reviewed sites have')} new names:")
        _say("  nasb-watch review --status suspicious")
    return 0


def cmd_mark(store: Store, args: argparse.Namespace) -> int:
    name = clean_name(refang(args.site))
    site = store.find(name) if name else None
    note = " ".join(args.note.split())
    if not note:
        _warn("Write a short note that says why.")
        return 1
    if site is None or not store.mark(site, args.status, note[:500]):
        _warn("That site is not in the list. `nasb-watch review` shows the names to use.")
        return 1
    _say(f"{defang(site)} is now {args.status}.")
    return 0


def cmd_export(store: Store, args: argparse.Namespace) -> int:
    sites = store.sites(("suspicious",))
    for path in export(sites, args.out or args.data / "export", datetime.now(UTC)):
        _say(str(path))
    waiting = len(store.sites(("new",)))
    _say(f"Written: {len(sites)} reviewed and suspicious. Left out: {waiting} not reviewed.")
    if late := sum(len(s.new_names) for s in sites):
        _say(f"Also left out: {_plural(late, 'name')} found after the review of its site.")
    return 0


def _between(low: int, high: int) -> type[int]:
    def number(text: str) -> int:
        value = int(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return value

    return number  # pyright: ignore[reportReturnType]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nasb-watch", description=__doc__)
    p.add_argument(
        "--data",
        type=Path,
        default=Path(os.environ.get("NASB_WATCH_DATA", "data")),
        help="folder for the hits (default: $NASB_WATCH_DATA or ./data)",
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("logs", help="list the certificate logs")
    s = sub.add_parser("scan", help="read new names from certificate logs")
    s.add_argument("--log", action="append", default=[], help="part of a log's name; repeatable")
    s.add_argument("--tiles", type=_between(1, 100_000), default=1500, help="most tiles per log")
    s.add_argument("--minutes", type=_between(1, 720), default=5, help="time limit for all logs")
    s.add_argument("--connections", type=_between(1, 8), default=4)
    s = sub.add_parser("search", help="search crt.sh for brand words (slow)")
    s.add_argument("words", nargs="*", help="default: the built-in brand words")
    s = sub.add_parser("check", help="check names from a file, without the network")
    s.add_argument("file", type=Path, help="one name on each line")
    s = sub.add_parser("enrich", help="look up registration dates of hits through RDAP")
    s.add_argument("--limit", type=_between(1, 1000), default=50)
    s = sub.add_parser("review", help="show hits, highest score first")
    s.add_argument("site", nargs="?", help="show one site with all its names")
    s.add_argument("--status", choices=("new", "suspicious", "clean"), default="new")
    s.add_argument("--min-score", type=int, default=0)
    s.add_argument("--limit", type=_between(1, 10_000), default=20)
    s = sub.add_parser("mark", help="record your decision about a site")
    s.add_argument("site")
    s.add_argument("status", choices=("suspicious", "clean", "new"))
    s.add_argument("--note", required=True)
    s = sub.add_parser("export", help="write reviewed suspicious sites as CSV, JSON and STIX 2.1")
    s.add_argument("--out", type=Path, help="folder (default: export/ in the data folder)")
    return p


def _run(client: Client, store: Store, args: argparse.Namespace) -> int:
    match args.command:
        case "logs":
            return cmd_logs(client, store)
        case "scan":
            return cmd_scan(client, store, args)
        case "search":
            return cmd_search(client, store, args)
        case "check":
            return cmd_check(store, args)
        case "enrich":
            return cmd_enrich(client, store, args)
        case "review":
            return cmd_review(store, args)
        case "mark":
            return cmd_mark(store, args)
        case _:
            pass
    return cmd_export(store, args)


def main(argv: list[str] | None = None, client: Client | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):  # Windows uses an old code page for a pipe
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        store = Store(args.data)
    except (OSError, sqlite3.Error, RuntimeError) as e:
        _warn(f"Can't use the data folder {args.data}: {e}")
        return 1
    client = client or Client()
    try:
        return _run(client, store, args)
    except FetchError as e:
        _warn(str(e))
        return 1
    except PermissionError as e:
        _warn(f"Can't write {e.filename}. Is it open in another program, such as Excel?")
        return 1
    except (OSError, sqlite3.Error) as e:
        _warn(str(e))
        return 1
    except KeyboardInterrupt:
        store.commit()
        _warn("Stopped. What was read so far is saved.")
        return 130
    finally:
        client.close()
        store.close()
