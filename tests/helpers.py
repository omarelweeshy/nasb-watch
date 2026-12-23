"""Canned answers in place of the network, and small builders."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from nasb_watch.web import Client, FetchError

LOG_LIST = "https://www.gstatic.com/ct/log_list/v3/log_list.json"
LOG_URL = "https://log.test/2027h1/"


class FakeClient(Client):
    """Answers from a dict and keeps the real rule about allowed hosts."""

    def __init__(self, pages: Mapping[str, bytes | Exception]) -> None:
        super().__init__(connect=self._no_network, sleep=lambda _: None)
        self.pages = dict(pages)
        self.asked: list[str] = []

    @staticmethod
    def _no_network(host: str, timeout: float) -> Any:
        raise AssertionError(f"tried to connect to {host}")

    def get(self, url: str, max_bytes: int, timeout: float = 20.0, tries: int = 4) -> bytes:
        if url.split("/")[2] not in self._gap:
            raise FetchError("refused: not an allowed https address")
        self.asked.append(url)
        page = self.pages.get(url, FetchError("answered 404", 404))
        if isinstance(page, Exception):
            raise page
        return page


def line(*names: object, common: object = None, ms: object = 1_797_000_000_000) -> bytes:
    item: dict[str, Any] = {"Timestamp": ms, "DNS": list(names)}
    if common is not None:
        item["Subject"] = {"CommonName": common}
    return json.dumps(item).encode()


def tile(*names: str) -> bytes:
    """256 entries: the given names first, then harmless ones."""
    lines = [line(n) for n in names]
    lines += [line(f"shop-{i}.test") for i in range(256 - len(lines))]
    return b"\n".join(lines) + b"\n"


def log_list(name: str = "Demo Sycamore2027h1", url: str = LOG_URL) -> bytes:
    log: dict[str, Any] = {
        "description": name,
        "monitoring_url": url,
        "state": {"usable": {}},
        "temporal_interval": {
            "start_inclusive": "2020-01-01T00:00:00Z",
            "end_exclusive": "2100-01-01T00:00:00Z",
        },
    }
    return json.dumps({"operators": [{"name": "Demo", "tiled_logs": [log]}]}).encode()
