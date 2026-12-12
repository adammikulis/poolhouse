"""Every download Strata pins is from a host the default policy lists, so a pinned fetch is never refused for its host."""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path

from poolhouse.net import policy

PINS = Path(__file__).resolve().parent.parent / "src" / "poolhouse" / "serve" / "strata" / "pins.json"


def urls(node) -> list[str]:
    """Every https URL in the JSON, wherever it is."""
    if isinstance(node, str):
        return [node] if node.startswith("https://") else []
    rows = node.values() if isinstance(node, dict) else node if isinstance(node, list) else []
    return [url for row in rows for url in urls(row)]


def test_every_pinned_download_host_is_listed_and_the_listing_names_no_wider_host(monkeypatch, tmp_path):
    for name in (policy.ENV, "HF_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    found = urls(json.loads(PINS.read_text(encoding="utf-8")))
    assert len(found) >= 3, found
    held = policy.Policy(path=tmp_path / "approvals")
    refused = sorted({urllib.parse.urlsplit(url).hostname for url in found if not held.listed(urllib.parse.urlsplit(url).hostname)})
    assert refused == [], f"pinned downloads from hosts the default policy does not list: {refused}"
    assert not held.listed("apple.com") and not held.listed("evil.developer.apple.com")
