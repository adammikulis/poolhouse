"""The daily agent job round trip as the scheduler runs it: from the job's folder inside Poolhouse's state, through the real
`poolhouse job start` to a real node.

PLUMBING ONLY: no model is asked. The model is a named file that is never read and the agent's runner is a stand-in process
that writes the end of the run as `done`; the project checks, the node's project rule, the session and the job are real.
"""

# ruff: noqa: F811  (the fixtures imported from other tests are these tests' arguments)
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_schedule import an_agent_job_step, unboxed  # noqa: F401 - unboxed is the fixture these tests use

from poolhouse import agent_job_record, caller, home, node_health, runtime_git
from poolhouse.board import place, session
from poolhouse.schedule import checks, execute

pytest_plugins = ["node_kit"]
pytestmark = [pytest.mark.usefixtures("unboxed"), pytest.mark.slow]

RUNNER = "import sys; from poolhouse import agent_job_record as record; record.end(sys.argv[1], 'done', '')"
START = f"""import sys
from poolhouse import agent_jobs, job_cli
agent_jobs.runner_argv = lambda name: (sys.executable, "-c", {RUNNER!r}, name)
raise SystemExit(job_cli.main(sys.argv[1:]))
"""
"""`poolhouse job` as it is, but for the runner it starts."""


@pytest.fixture
def scheduler(workspace_node, tmp_path, monkeypatch):
    """A node that holds no project, and the environment of the scheduler's own process: no session and no agent marker."""
    for key in (*caller.AGENT_MARKERS, session.AGENT_ENV, session.TOKEN_ENV, session.SUBAGENT_ENV, "POOLHOUSE_SESSION_ID",
                "POOLHOUSE_SESSION_HARNESS", "CODEX_THREAD_ID", place.BOARD_ENV):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(node_health, "default_state", lambda: workspace_node.state)
    installed = type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()
    monkeypatch.setattr(checks, "discover", SimpleNamespace(discover=lambda: [installed]))
    monkeypatch.setattr(execute, "_own", lambda _module, *words: [sys.executable, "-c", START, *words])
    return workspace_node


def test_the_round_trip_step_works_in_a_scratch_project_outside_poolhouses_state(scheduler, tmp_path):
    run, _step = an_agent_job_step(tmp_path, lambda: "")
    assert home.home().resolve() in run.folder.resolve().parents, "the scheduler's job folder is inside Poolhouse's state"
    for number in (1, 2):   # the next day's check works as the first did
        state, why = checks.step(run, {"check": "agent-round-trip", "n": number})
        assert state == "ok", f"{why}\n{Path(run.log.name).read_text(encoding='utf-8')}"
    worked = [Path(agent_job_record.load(name).source) for name in agent_job_record.names()]
    assert len(worked) == 2 and worked[0] != worked[1], worked
    for folder in worked:
        assert home.home().resolve() not in folder.parents, folder
        assert not folder.exists(), "the scratch folder is removed with the check"
    assert scheduler.client.call("project_list") == [], "the scratch project is not left registered"


def test_a_scratch_project_left_by_an_interrupted_check_is_replaced(scheduler, tmp_path):
    run, _step = an_agent_job_step(tmp_path, lambda: "")
    gone = tmp_path / "left"
    gone.mkdir()
    runtime_git.git(gone, "init", "-q", env=runtime_git.environment(account=True))
    place.take(scheduler.client, gone.resolve(), gone.resolve(), board="daily-check")
    shutil.rmtree(gone)
    state, why = checks.step(run, {"check": "agent-round-trip", "n": 1})
    assert state == "ok", why
    assert scheduler.client.call("project_list") == []
