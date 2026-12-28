"""`poolhouse doctor pool`: each thing two devices need of each other is one row, and what could not be checked is never ok.

The node's replies here are canned, for the plumbing from a pool status to rows and exit codes only.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from poolhouse import doctor
from poolhouse.board.client import Denied


def canned(said: dict):
    return SimpleNamespace(capability=lambda _: said), lambda: None


def pool(*others: dict) -> dict:
    members = [{"name": "here", "fingerprint": "a" * 64, "status": "active", "self": True, "build_state": "self"}]
    members += [{"name": "Mac", "fingerprint": "b" * 64, "status": "active", "reach": "direct", "build_state": "current",
                 "boards": ["demo-1", "pool"], **other} for other in others]
    return {"build": {"state": "current"}, "members": members}


@pytest.fixture(autouse=True)
def node(monkeypatch):
    """Canned replies (plumbing): the other device takes tests and this folder is board demo-1."""
    monkeypatch.setattr(doctor.place, "existing", lambda client, path: "demo-1")
    monkeypatch.setattr(doctor, "Client", lambda: None)
    monkeypatch.setattr(doctor, "_shards", lambda: canned({"accepts": True}))


def rows(shown: dict | None) -> dict:
    return {row.name: row for row in doctor.pool_findings(shown)}


def test_no_node_is_not_checked_and_never_ok():
    found = rows(None)
    assert list(found) == ["pool"] and not found["pool"].good
    assert "not checked" in found["pool"].said and found["pool"].fix == ["poolhouse", "runtime", "ensure"]


def test_a_device_alone_is_told_how_to_join():
    found = rows(pool())
    assert found["pool: joined"].said == "no other device" and "poolhouse pool join" in found["pool: joined"].note


def test_a_shared_board_is_ok_however_quiet_it_is():
    assert all(row.good for row in rows(pool({})).values())


def test_a_board_the_other_device_does_not_keep_is_not_shared():
    row = rows(pool({"boards": ["pool"]}))["project: shared with Mac"]
    assert not row.good and row.said.startswith("not shared") and "`poolhouse project share Mac`" in row.note


@pytest.mark.parametrize("member", [{"reach": "none"}, {"boards": None}])
def test_an_offline_or_unsynced_member_is_not_checked_rather_than_not_shared(member):
    row = rows(pool(member))["project: shared with Mac"]
    assert not row.good and row.said.startswith("not checked") and "not shared" not in row.said


def test_a_device_that_refuses_tests_says_why_and_what_to_run(monkeypatch):
    monkeypatch.setattr(doctor, "_shards", lambda: canned({"accepts": False, "reason": "no Python 3.13"}))
    row = rows(pool({}))["tests: Mac"]
    assert not row.good and row.said == "no Python 3.13" and "poolhouse runtime update" in row.note


@pytest.mark.parametrize(("reason", "note"), [
    ("preparing: this device is installing the test environment", "again in a few minutes"),
    ("the test environment could not be prepared: no room on the disk; it is tried again in 2 min", "put right on Mac what it says")])
def test_a_reason_a_newer_build_does_not_change_is_not_answered_with_an_update(monkeypatch, reason, note):
    monkeypatch.setattr(doctor, "_shards", lambda: canned({"accepts": False, "reason": reason}))
    row = rows(pool({}))["tests: Mac"]
    assert row.said == reason and note in row.note and "runtime update" not in row.note


def test_a_plain_terminal_registers_its_own_session_for_the_tests_row(monkeypatch):
    monkeypatch.undo()
    calls = []

    def no_session(session=None):
        if session is None:
            raise Denied("denied", "no token")
        return session

    monkeypatch.setattr(doctor, "Shards", no_session)
    monkeypatch.setattr(doctor, "Client", lambda: SimpleNamespace(call=lambda *a, **k: calls.append(a) or {"token": "t"}))
    shards, done = doctor._shards()
    done()
    assert shards.token == "t" and [(c[0], c[1]) for c in calls] == [("register", "pool"), ("retire", "pool")]


@pytest.mark.parametrize(("shown", "status"), [(None, 1), (pool({}), 0), (pool({"boards": []}), 1)])
def test_the_command_exits_by_what_the_rows_say(monkeypatch, capsys, shown, status):
    monkeypatch.setattr(doctor.node_pool, "status", lambda: shown)
    assert doctor.main(["pool"]) == status
