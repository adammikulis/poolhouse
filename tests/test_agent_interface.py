"""Agent command and recorded identity plumbing; no model is called."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse import agent_task_record, agent_task_store, agent_tasks
from poolhouse.cli.registry import registry
from poolhouse.isolation import ancestry


@pytest.mark.parametrize("module", ["poolhouse.agent_task_run", "poolhouse.delegate_run"])
def test_running_jobs_keep_their_unattended_protection_across_the_public_rename(monkeypatch, module):
    # Process-table plumbing only; no agent or model is launched.
    parent = SimpleNamespace(pid=2, cmdline=lambda: ["python", "-m", module, "agent-abcdef"], parent=lambda: None)
    command = SimpleNamespace(pid=3, cmdline=lambda: ["python", "-c", "plumbing"], parent=lambda: parent)
    monkeypatch.setattr(ancestry.psutil, "Process", lambda: command)
    assert ancestry.unattended()


def test_one_agent_command_exposes_foreground_and_background_tasks():
    commands = registry(Path(__file__).resolve().parents[1] / "pyproject.toml")
    assert "delegate" not in commands
    assert commands["agent"].target == "poolhouse.agent_tasks:main"
    parser = agent_tasks.COMMANDS.parser()
    foreground = parser.parse_args(["ask", "describe the project", "--model", "Qwen3.8-Flash-Next"])
    background = parser.parse_args(["start", "--task", "describe the project"])
    assert foreground.prompt == background.task == "describe the project"
    assert foreground.model == "Qwen3.8-Flash-Next"
    assert "delegate" not in parser.format_help().lower()


def test_task_view_separates_the_leased_model_from_its_harness(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    agent_task_store.save(agent_task_store.AgentTask(
        "agent-abcdef", "lead", "board", "inspect files", str(tmp_path), "requested-alias",
        native=["requested-alias", "opencode", "native-id"]))
    agent_task_store.keep("agent-abcdef", run={"served": {"alias": "Qwen3.8-Flash-Next", "file": "Qwen3.8.gguf"}})
    seen = agent_task_record.view("agent-abcdef")
    assert seen["model"] == "Qwen3.8-Flash-Next"
    assert seen["harness"] == "opencode"
    assert seen["requested_model"] == "requested-alias"
    record = agent_task_store.load("agent-abcdef")
    assert record is not None
    assert "Qwen3.8-Flash-Next  harness:opencode" in agent_tasks._row(record)


def test_task_view_does_not_invent_a_harness_for_old_command_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    agent_task_store.save(agent_task_store.AgentTask(
        "agent-abcdef", "lead", "board", "inspect files", str(tmp_path), "Qwen3.8.gguf",
        native=["Qwen3.8", "poolhouse-agent", "native-id"]))
    seen = agent_task_record.view("agent-abcdef")
    assert seen["model"] == seen["harness"] == ""
    assert seen["requested_model"] == "Qwen3.8.gguf"
    record = agent_task_store.load("agent-abcdef")
    assert record is not None
    assert "requested:Qwen3.8.gguf  harness:unknown" in agent_tasks._row(record)
    agent_task_store.keep("agent-abcdef", run={"harness": "opencode"})
    assert agent_task_record.view("agent-abcdef")["harness"] == "opencode"
