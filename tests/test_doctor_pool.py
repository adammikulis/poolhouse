"""`poolhouse doctor pool`: each thing two devices need of each other is one row, with its reason."""

from __future__ import annotations

import time
from types import SimpleNamespace

from poolhouse import doctor


def pool(*others: str) -> dict:
    members = [{"name": "here", "fingerprint": "a" * 64, "status": "active", "self": True, "build_state": "self"}]
    members += [{"name": name, "fingerprint": "b" * 64, "status": "active", "reach": "direct", "build_state": "current"} for name in others]
    return {"build": {"state": "current"}, "members": members}


def test_a_device_alone_is_told_how_to_join():
    rows = doctor.pool_findings(pool())
    assert rows[0].said == "no other device" and "poolhouse pool join" in rows[0].note
    assert not [r for r in rows if r.name.startswith(("tests", "messages"))]


def test_each_other_device_has_a_tests_row_with_its_reason(monkeypatch):
    monkeypatch.setattr(doctor, "Shards", lambda: SimpleNamespace(capability=lambda _: {"accepts": False, "reason": "no Python 3.13"}))
    monkeypatch.setattr(doctor, "_message_finding", lambda: doctor.Finding(name="messages: this project", good=True, said="x"))
    rows = {r.name: r for r in doctor.pool_findings(pool("Mac"))}
    assert rows["pool: joined"].said == "with Mac" and rows["reach: Mac"].good
    assert not rows["tests: Mac"].good and rows["tests: Mac"].said == "no Python 3.13"


def messages(monkeypatch, *entries):
    pages = [SimpleNamespace(entries=list(entries), cursor={"x": 1}), SimpleNamespace(entries=[], cursor={})]
    monkeypatch.setattr(doctor.board_session, "connect", lambda: SimpleNamespace(board="demo-1", read=lambda **_: pages.pop(0)))
    return doctor._message_finding()


def test_only_another_devices_recent_entry_counts_as_messages_arriving(monkeypatch):
    now = int(time.time() * 1000)
    mine, theirs = SimpleNamespace(foreign=False, at_ms=now), SimpleNamespace(foreign=True, at_ms=now)
    old = SimpleNamespace(foreign=True, at_ms=now - 3 * 24 * 3600 * 1000)
    assert messages(monkeypatch, mine, theirs).good
    assert not messages(monkeypatch, mine, old).good
