"""When was a domain registered? Asked from the registry through RDAP, never from the site.

Only the registration date is kept. An RDAP answer can hold personal data about the owner, and
none of that is read or stored.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from nasb_watch.web import Client, FetchError

BOOTSTRAP_HOST = "data.iana.org"
BOOTSTRAP_URL = f"https://{BOOTSTRAP_HOST}/rdap/dns.json"
GAP = 1.5
_MAX_ANSWER = 2_000_000


def parse_bootstrap(raw: bytes) -> dict[str, str]:
    """Top-level domain -> RDAP address of its registry."""
    out: dict[str, str] = {}
    try:
        for tlds, urls in json.loads(raw)["services"]:
            url = next((u for u in urls if u.startswith("https://")), None)
            if url:
                out.update({t.lower(): url.rstrip("/") + "/" for t in tlds})
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise FetchError("the RDAP list has an unexpected format") from e
    return out


def registered_on(raw: bytes) -> date | None:
    try:
        events: Any = json.loads(raw).get("events") or []
        for event in events:
            if event.get("eventAction") == "registration":
                return datetime.fromisoformat(event["eventDate"]).date()
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None
    return None


class Registry:
    def __init__(self, client: Client) -> None:
        client.allow(BOOTSTRAP_HOST)
        self._client = client
        self._servers = parse_bootstrap(client.get(BOOTSTRAP_URL, _MAX_ANSWER))

    def lookup(self, site: str) -> tuple[date | None, str]:
        """(registration date, what happened). `site` must have passed names.clean_name."""
        server = self._servers.get(site.rpartition(".")[2])
        if server is None:
            return None, "no RDAP service for this ending"
        self._client.allow(urlsplit(server).hostname or "", gap=GAP)
        try:
            found = registered_on(self._client.get(f"{server}domain/{site}", _MAX_ANSWER))
        except FetchError as e:
            if e.status == 404:
                return None, "not found in the registry"
            raise
        return found, "ok" if found else "no date in the answer"
