"""A subagent the start hook could not register is registered at its first command that acts as a session (`subagent_register`)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from node_kit import SRC

from poolhouse.board import session as board_session
from poolhouse.net import git

pytest_plugins = ["node_kit"]
HOOKS = Path(__file__).resolve().parents[1] / "scripts/hooks"
AGENT = "abcdef12345"


def loaded(name: str):
    loader = importlib.machinery.SourceFileLoader(f"tested_{name.replace('-', '_')}", str(HOOKS / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def test_a_spawn_slower_than_thirty_seconds_is_waited_for(monkeypatch, tmp_path):
    """The command line took over 30 s on a loaded machine, and the start hook gave up on it, leaving the subagent no name."""
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path / "hookstate"))
    start = loaded("claude-subagent-start")
    monkeypatch.setattr(start.workspace_hook, "parent_environment", lambda event, stage: {})
    monkeypatch.setattr(start.workspace_hook, "own_environment", lambda event, stage: None)

    def slow(command, *, timeout, **_):
        if command[1] == "spawn" and timeout < 90:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0, json.dumps({"id": "agent-aaaaaa", "parent": "agent-bbbbbb"}), "")

    monkeypatch.setattr(start.workspace_hook.subprocess, "run", slow)
    brief = start.workspace_brief({"agent_id": AGENT, "cwd": str(tmp_path)})
    assert "could not register" not in brief
    [held] = (tmp_path / "hookstate" / "subagents").glob("*.json")
    assert json.loads(held.read_text())["name"] == "agent-aaaaaa"


def test_a_subagent_the_start_hook_did_not_register_is_registered_at_its_first_command(tmp_path, workspace_node, monkeypatch):
    """The start hook never registered it (the node's pipe was gone, or the harness cancelled it): its first workspace command does,
    as a child of the session that started it, and the record its shell takes names the subagent, never that session."""
    project = tmp_path / "project"
    git.run(["init", "-b", "development", str(project)])
    owner = workspace_node.member("project-owner")
    workspace_node.allow(owner, "source_add")
    workspace_node.client.call("project_add", "", owner.token, id=workspace_node.board, kind="folder", path=str(project))
    lead = workspace_node.member("sess1")
    state = tmp_path / "hookstate"
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(state))
    monkeypatch.setenv("PYTHONPATH", SRC)
    monkeypatch.setenv("POOLHOUSE_NONINTERACTIVE", "1")
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    event = {"tool_name": "Bash", "session_id": "sess1", "agent_id": AGENT, "agent_type": "general-purpose", "cwd": str(project),
             "tool_input": {"command": "poolhouse-workspace whoami"}}

    done = subprocess.run([sys.executable, str(HOOKS / "claude-bash-guard")], input=json.dumps(event), text=True,
                          capture_output=True, timeout=300, check=False)

    assert done.returncode == 0, done.stderr
    child = board_session.find("claude-code", AGENT, cwd=project, client=workspace_node.client)
    assert child and child != lead.name, done.stderr
    agents = {a.name: a for a in workspace_node.session(lead).agents()}
    assert agents[child].parent == lead.name
    [held] = (state / "shell").glob("*/call-*.json")
    record = json.loads(held.read_text())
    assert (record["agent"], record["name"]) == (AGENT, child)
    assert child in done.stdout


@pytest.mark.parametrize("command", ["ls -la", "cat README.md"])
def test_a_command_that_acts_as_no_session_registers_nobody(monkeypatch, tmp_path, command):
    """Registering costs a board call, so a plain command of an unnamed subagent does not wait for one."""
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path / "hookstate"))
    guard = loaded("claude-bash-guard")
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))
    guard.name_caller({"session_id": "sess1", "agent_id": AGENT, "cwd": str(tmp_path), "tool_input": {"command": command}})
    assert not ran
