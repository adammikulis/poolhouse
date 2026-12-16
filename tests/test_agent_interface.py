"""Agent command and recorded identity plumbing; no model is called."""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import poolhouse
from poolhouse import agent_job_record, agent_job_store, agent_jobs, home
from poolhouse.cli.registry import registry
from poolhouse.isolation import ancestry


@pytest.mark.parametrize("module", ["poolhouse.agent_job_run", "poolhouse.agent_task_run", "poolhouse.delegate_run"])
def test_running_jobs_keep_their_unattended_protection_across_the_public_rename(monkeypatch, module):
    # Process-table plumbing only; no agent or model is launched.
    def unreadable():   # a runner whose state cannot be told is taken to run on this one
        raise ancestry.psutil.AccessDenied(2)

    parent = SimpleNamespace(pid=2, cmdline=lambda: ["python", "-m", module, "agent-abcdef"], parent=lambda: None, environ=unreadable)
    command = SimpleNamespace(pid=3, cmdline=lambda: ["python", "-c", "plumbing"], parent=lambda: parent)
    monkeypatch.setattr(ancestry.psutil, "Process", lambda: command)
    assert ancestry.unattended()


RUNNER = """# PLUMBING ONLY: a process the table shows as an unattended agent's runner; it runs one command below itself, and no agent or model
import os, subprocess, sys
raise SystemExit(subprocess.run([sys.executable, "-c", sys.argv[1]], env={**os.environ, "POOLHOUSE_HOME": sys.argv[2]}).returncode)
"""
ASK = "from poolhouse.isolation import ancestry; print(ancestry.unattended())"


@pytest.mark.parametrize(("command", "state", "refused"), [
    ("import pytest; " + ASK, "a test's own", False),
    ("import pytest; " + ASK, "the runner's", True),
    ("import pytest; " + ASK, "the account's", True),
    (ASK, "a test's own", True),
], ids=["a test run on a state of its own", "a test run on the runner's state", "a test run on the account's state", "no test run"])
def test_an_unattended_runner_limits_what_it_started_on_its_own_setup_and_not_a_tests(tmp_path, command, state, refused):
    """An agent runs the tests it was given, and they start agents on state made for them; what its runner, and the account, run on stays
    out of reach."""
    states = {"a test's own": tmp_path / "mine", "the runner's": tmp_path / "runner", "the account's": home.account_roots()[0]}
    for made in (states["a test's own"], states["the runner's"]):
        made.mkdir()
    assert _asked_below_a_runner(command, states["the runner's"], states[state]) == str(refused)


def _asked_below_a_runner(command: str, runners: Path, mine: Path) -> str:
    """What ``command``, on the state ``mine``, prints below a runner on the state ``runners``."""
    env = {**os.environ, "POOLHOUSE_HOME": str(runners), "PYTHONPATH": str(Path(poolhouse.__file__).parents[1])}
    return subprocess.run([sys.executable, "-c", RUNNER, command, str(mine), "-m", ancestry.UNATTENDED[0]], env=env,
                          capture_output=True, text=True, timeout=60, check=True).stdout.strip()


@pytest.mark.parametrize("spelled", ["the runner's", "the account's", "not made yet"])
def test_another_spelling_of_a_state_a_runner_limits_is_no_other_state(tmp_path, spelled):
    """A state root is one folder however its path is spelled; where neither is made yet that cannot be told, and the runner's limit holds."""
    account, runners = home.account_roots()[0], tmp_path.resolve() / "runner"
    mine = runners.with_name("RUNNER")
    if spelled != "not made yet":
        runners.mkdir()
    if spelled == "the account's":   # through macOS's data volume, elsewhere in other letter case
        mine = Path(f"/System/Volumes/Data{account}") if sys.platform == "darwin" else account.with_name(account.name.upper())
    # a file system that keeps case makes another folder of another case: the file system says which this one is
    refused = {"the runner's": mine.exists(), "the account's": mine.exists() or not account.exists(), "not made yet": True}[spelled]
    assert _asked_below_a_runner("import pytest; " + ASK, runners, mine) == str(refused)


def test_one_agent_command_exposes_foreground_and_background_tasks():
    commands = registry(Path(__file__).resolve().parents[1] / "pyproject.toml")
    assert "delegate" not in commands
    assert commands["job"].target == "poolhouse.agent_jobs:main" and "agent" not in commands and "jobs" not in commands
    parser = agent_jobs.COMMANDS.parser()
    foreground = parser.parse_args(["ask", "describe the project", "--model", "Qwen3.8-Flash-Next"])
    background = parser.parse_args(["start", "--task", "describe the project"])
    assert foreground.prompt == background.task == "describe the project"
    assert foreground.model == "Qwen3.8-Flash-Next"
    assert "delegate" not in parser.format_help().lower()


def test_posted_job_view_separates_the_leased_model_from_its_harness(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    agent_job_store.save(agent_job_store.AgentJob(
        "agent-abcdef", "lead", "board", "inspect files", str(tmp_path), "requested-alias",
        native=["requested-alias", "opencode", "native-id"]))
    agent_job_store.keep("agent-abcdef", run={"served": {"alias": "Qwen3.8-Flash-Next", "file": "Qwen3.8.gguf"}})
    seen = agent_job_record.view("agent-abcdef")
    assert seen["model"] == "Qwen3.8-Flash-Next"
    assert seen["harness"] == "opencode"
    assert seen["requested_model"] == "requested-alias"
    record = agent_job_store.load("agent-abcdef")
    assert record is not None
    assert "Qwen3.8-Flash-Next  harness:opencode" in agent_jobs._row(record)


def test_posted_job_view_does_not_invent_a_harness_when_none_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    agent_job_store.save(agent_job_store.AgentJob(
        "agent-abcdef", "lead", "board", "inspect files", str(tmp_path), "Qwen3.8.gguf"))
    seen = agent_job_record.view("agent-abcdef")
    assert seen["model"] == seen["harness"] == ""
    assert seen["requested_model"] == "Qwen3.8.gguf"
    record = agent_job_store.load("agent-abcdef")
    assert record is not None
    assert "requested:Qwen3.8.gguf  harness:unknown" in agent_jobs._row(record)
    agent_job_store.keep("agent-abcdef", run={"harness": "opencode"})
    assert agent_job_record.view("agent-abcdef")["harness"] == "opencode"
