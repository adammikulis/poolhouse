"""Shared fixtures for isolation gate tests: a terminal, a lead session and a subagent on a real node."""

from __future__ import annotations

import pytest

from poolhouse import authority, node_health
from tests.isolation_kit import person_home, registered_project

MARKERS = ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE", "CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID", "POOLHOUSE_SESSION_ID")


@pytest.fixture
def terminal(tmp_path, monkeypatch, workspace_node):
    """A process outside any agent on a real node: no marker and no session above it, the gates delegated, a home with credential folders, the
    node's root as the state root, and a git project the node holds."""
    for name in (*MARKERS, "POOLHOUSE_WORKSPACE_AGENT", "POOLHOUSE_SUBAGENT", authority.FLOOR_ENV):
        monkeypatch.delenv(name, raising=False)
    person_home(tmp_path, monkeypatch)
    monkeypatch.setenv("POOLHOUSE_HOME", str(workspace_node.state.parent))
    monkeypatch.setenv("POOLHOUSE_BOARD", workspace_node.board)
    return registered_project(tmp_path, workspace_node)


@pytest.fixture
def lead(terminal, workspace_node, monkeypatch):
    """The live main agent session of a real node: marked, named, authenticated by its token."""
    actor = workspace_node.member("lead")
    monkeypatch.setattr(node_health, "default_state", lambda: workspace_node.state)
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", actor.name)
    monkeypatch.setenv("CLAUDECODE", "1")
    return actor


@pytest.fixture
def subagent(lead, workspace_node, monkeypatch):
    """A helper of the lead on the same node, as a subagent runs the launcher in its own shell."""
    kid = workspace_node.member("kid", parent=lead)
    monkeypatch.setenv("POOLHOUSE_WORKSPACE_AGENT", kid.name)
    return kid