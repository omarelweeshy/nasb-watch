"""Write the sites a person marked as suspicious as CSV, JSON and STIX 2.1.

`export` drops everything else, whatever it is given. That includes names of a marked site that
were found after the review, because nobody has looked at those.
"""

from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from egy_ioc.brands import BRANDS_BY_ID

from nasb_watch.store import Site

# Fixed, so the same site gets the same STIX id in every export. Never change it.
NAMESPACE = uuid.UUID("6e4672b5-1bf2-4c56-a6e1-2f335c4912d0")
NOTICE = (
    "Names that look like an Egyptian brand and that a person marked as suspicious. "
    "This is not proof of a scam. Check each one before you block or report it."
)
_COLUMNS = (
    "site", "names", "brand", "score", "reasons", "first_seen", "registered", "note", "reviewed_at"
)  # fmt: skip


def _row(s: Site) -> dict[str, Any]:
    return {
        "site": s.site,
        "names": list(s.reviewed_names),
        "brand": BRANDS_BY_ID[s.brand].name,
        "score": s.score,
        "reasons": list(s.reasons),
        "first_seen": s.first_seen.isoformat(),
        "registered": s.registered.isoformat() if s.registered else None,
        "note": s.note,
        "reviewed_at": s.reviewed_at.isoformat() if s.reviewed_at else None,
    }


def _cell(value: Any) -> str:
    """Text for one CSV cell. A leading =, +, - or @ would run as a formula in a spreadsheet."""
    text = "; ".join(value) if isinstance(value, list) else "" if value is None else str(value)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    text = " ".join(text.split())
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def to_csv(sites: Iterable[Site]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(_COLUMNS)
    writer.writerows([_cell(row[c]) for c in _COLUMNS] for row in map(_row, sites))
    return out.getvalue()


def to_json(sites: Iterable[Site], now: datetime) -> str:
    doc = {"notice": NOTICE, "exported_at": now.isoformat(), "sites": [_row(s) for s in sites]}
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def to_stix(sites: Iterable[Site]) -> dict[str, Any]:
    """One indicator per site. The pattern lists only the names seen in certificates."""
    objects: list[dict[str, Any]] = []
    for s in sites:
        # Names hold only letters, digits, dots, hyphens and underscores: nothing to escape.
        pattern = " OR ".join(f"domain-name:value = '{n}'" for n in s.reviewed_names)
        said = "; ".join(s.reasons)
        objects.append(
            {
                "type": "indicator",
                "spec_version": "2.1",
                "id": f"indicator--{uuid.uuid5(NAMESPACE, s.site)}",
                "created": _stamp(s.found_at),
                "modified": _stamp(max(s.updated_at, s.found_at)),
                "name": f"Possible lookalike of {BRANDS_BY_ID[s.brand].name}: {s.site}",
                "description": f"Why: {said}. Reviewer's note: {s.note}. {NOTICE}",
                "indicator_types": ["anomalous-activity"],
                "pattern": f"[{pattern}]",
                "pattern_type": "stix",
                "pattern_version": "2.1",
                "valid_from": _stamp(s.first_seen),
                "labels": ["lookalike-domain", f"brand-{s.brand.replace('_', '-')}"],
            }
        )
    key = "|".join(sorted(f"{o['id']}{o['modified']}" for o in objects))
    bundle: dict[str, Any] = {"type": "bundle", "id": f"bundle--{uuid.uuid5(NAMESPACE, key)}"}
    if objects:  # STIX: the list must not be empty when it is there
        bundle["objects"] = objects
    return bundle


def export(sites: Iterable[Site], folder: Path, now: datetime) -> list[Path]:
    chosen = [s for s in sites if s.status == "suspicious" and s.reviewed_at]
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        "nasb-watch.csv": "\ufeff" + to_csv(chosen),  # the mark tells Excel that it is UTF-8
        "nasb-watch.json": to_json(chosen, now),
        "nasb-watch.stix.json": json.dumps(to_stix(chosen), indent=2, ensure_ascii=False) + "\n",
    }
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    return [folder / name for name in files]
