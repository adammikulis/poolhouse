"""What belongs to the device needs no project, and the first command of a session in a repository registers what is missing.

The node is a scripted stand-in for the few plumbing calls these paths make (project lookup, project add, session lookup, register); no model is
involved. The same paths against a real node are walked by the live proof in the pull request.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest

from poolhouse.board import credentials, place, session as board_session
from poolhouse.board.client import Denied
from poolhouse.testfarm import client as testfarm_client, consent
from poolhouse.workspace import board_cli

NOT_PART = "this directory is not part of a project: register it with project_add"
NO_SESSION = "no session of that harness and id is registered on this board"
NATIVE = "native-session-1"


class ScriptedNode:
    """A node that holds the projects and sessions a test gives it, and records every call."""

    def __init__(self, state: Path, project: str | None = None) -> None:
        self.state = state
        self.person = None
        self.autostart = False
        self.timeout = 2.0
        self.project = project
        self.sessions: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, dict]] = []

    def call(self, method: str, board: str = "", token: str = "", **params):
        self.calls.append((method, board, params))
        if method == "project_resolve":
            if self.project is None:
                raise Denied("denied", NOT_PART)
            return {"board": self.project}
        if method == "project_add":
            self.project = params["id"]
            return {}
        if method == "session_lookup":
            found = self.sessions.get((board, params["session"]))
            if found is None:
                raise Denied("denied", NO_SESSION)
            return {"name": found, "parent": ""}
        if method == "register":
            name = f"claude-{len(self.sessions) + 1:06x}"
            self.sessions[(board, params["session"])] = name
            return {"name": name, "token": f"token-of-{name}", "parent": "", "created": True}
        if method == "shard_consent":
            return {"enabled": True, "allowed": [], "python": params.get("python", ""), "repo": params.get("repo", "")}
        raise AssertionError(f"unscripted call {method}")

    def methods(self) -> list[str]:
        return [method for method, _, _ in self.calls]

    def boards_of(self, method: str) -> list[str]:
        return [board for name, board, _ in self.calls if name == method]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """A Claude Code session at a directory: its native id in the environment, every other way to be named removed, tokens kept in memory."""
    for name in ("POOLHOUSE_WORKSPACE_AGENT", "POOLHOUSE_WORKSPACE_TOKEN", "POOLHOUSE_SUBAGENT", "CODEX_THREAD_ID", "POOLHOUSE_SESSION_ID",
                 "POOLHOUSE_SESSION_HARNESS", place.BOARD_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", NATIVE)
    kept: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(credentials, "store", lambda state, board, name, token, parent="": kept.__setitem__((board, name), token))
    monkeypatch.setattr(credentials, "load", lambda state, board, name: kept[(board, name)])
    return tmp_path


def repository(root: Path) -> Path:
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def test_a_session_outside_every_project_gets_its_own_session_on_the_device_board(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    held = board_session.device(node)
    assert held.board == place.DEVICE and held.name.startswith("claude-")
    assert node.boards_of("register") == [place.DEVICE], "the session registered on the device's own board"
    assert "project_add" not in node.methods(), "a device-level session adds no project"
    again = board_session.device(node)
    assert again.name == held.name and node.boards_of("register") == [place.DEVICE], "asked again it is the same session, registered once"


def test_a_session_inside_a_project_keeps_its_project_session(harness, monkeypatch):
    node = ScriptedNode(harness, project="shop-abc123")
    monkeypatch.chdir(harness)
    assert board_session.device(node).board == "shop-abc123"
    assert place.DEVICE not in node.boards_of("register")


def test_the_test_shard_commands_ask_for_the_device_session_not_a_project(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    monkeypatch.setattr(consent, "pool_devices", lambda: [])
    held = consent.switch("on", python="/py", repo="/repo", client=node)
    assert held["enabled"] is True and node.boards_of("register") == [place.DEVICE]
    shards = testfarm_client.Shards(board_session.device(node))
    assert shards.session.board == place.DEVICE


def test_the_shards_of_a_command_connect_on_the_device_board(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    monkeypatch.setattr(board_session, "Client", lambda *a, **k: node)
    assert testfarm_client.Shards().session.board == place.DEVICE


def command(**over) -> argparse.Namespace:
    return argparse.Namespace(**{"token_file": "", "agent": "", "board": "", **over})


def test_the_first_command_in_a_repository_the_node_does_not_hold_registers_it_and_the_session(harness, monkeypatch):
    node = ScriptedNode(harness)
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(board_cli, "Client", lambda *a, **k: node)
    monkeypatch.setattr(board_cli.node_launch, "default_state", lambda: harness)
    held = board_cli.connect(command())
    assert node.methods().count("project_add") == 1 and held.board == node.project and held.name.startswith("claude-")
    assert board_cli.connect(command()).name == held.name and node.methods().count("project_add") == 1, "the second command registers nothing more"


def test_a_folder_that_is_no_repository_stays_refused_and_nothing_is_added(harness, monkeypatch):
    node = ScriptedNode(harness)
    monkeypatch.chdir(harness)
    monkeypatch.setattr(board_cli, "Client", lambda *a, **k: node)
    monkeypatch.setattr(board_cli.node_launch, "default_state", lambda: harness)
    with pytest.raises(Denied, match="not part of a project"):
        board_cli.connect(command())
    assert "project_add" not in node.methods()


def test_a_board_that_was_named_is_used_as_named_and_adds_no_project(harness, monkeypatch):
    node = ScriptedNode(harness)
    repo = repository(harness / "shop")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(board_cli, "Client", lambda *a, **k: node)
    monkeypatch.setattr(board_cli.node_launch, "default_state", lambda: harness)
    assert board_cli.connect(command(board="chosen")).board == "chosen"
    assert "project_add" not in node.methods()
