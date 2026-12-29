"""What the tests of `poolhouse job` share: a real node with a project and a lead session, and a runner that is a stand-in process.

    pytest_plugins = ["node_kit", "agent_job_kit"]
"""

from __future__ import annotations

import os
import signal
import sys
import time

import psutil
import pytest
from harness_kit import checkouts

from poolhouse import (
    agent_job_record,
    agent_job_run,
    agent_jobs,
    caller,
    job_cli,
    jobs,
    node_health,
    procscan,
)
from poolhouse.board import place, session

STAND_IN = "import time; time.sleep(300)"
STOP_RUN = jobs.stop_run
"""The real end of a run: a test that gives `stop` another one (`this_process_runs`) must still end the stand-ins with it."""


@pytest.fixture
def lead_node(workspace_node, tmp_path, monkeypatch):
    """A node, a linked worktree of a project it knows (where a lead works, and the one kind of checkout `--in-place` may edit), and a lead
    session whose native id the command's environment names."""
    for key in (*caller.AGENT_MARKERS, session.AGENT_ENV, session.TOKEN_ENV, session.SUBAGENT_ENV, "POOLHOUSE_SESSION_ID",
                "POOLHOUSE_SESSION_HARNESS", "CODEX_THREAD_ID", place.BOARD_ENV):
        monkeypatch.delenv(key, raising=False)
    project = checkouts(tmp_path / "work").checkout
    workspace_node.board = place.resolve(workspace_node.client, project)
    lead = workspace_node.member("lead-main")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", lead.session)
    monkeypatch.setattr(node_health, "default_state", lambda: workspace_node.state)
    monkeypatch.delenv("POOLHOUSE_AUTHORITY_FLOOR", raising=False)
    monkeypatch.chdir(project)
    return workspace_node, lead, project


@pytest.fixture
def detached(monkeypatch):
    """The agent's runner as a stand-in (canned plumbing, not a model): `agent_jobs.runner_argv` still builds the real command of the runner,
    which is recorded, but the job's argv is a sleeping interpreter, so no module runs and nothing leases a model. The job, its run, the
    watcher and the process group are the real ones, and every run still going is stopped with the test."""
    asked: list[dict] = []

    def stand_in(name):
        real = jobs.module_command(agent_job_run.__name__, [name], same_interpreter=True)
        asked.append({"module": real[real.index("-m") + 1], "argv": real[real.index("-m") + 2:]})
        return (sys.executable, "-c", STAND_IN)

    monkeypatch.setattr(agent_jobs, "runner_argv", stand_in)
    yield asked
    for job in jobs.of_kind(agent_job_record.KIND):
        run = jobs.latest(job)
        if run is None:
            continue
        if run.pid == os.getpid():   # this process stands in for the runner (`this_process_runs`): its run ends, and it is not signalled
            if not run.outcome:
                jobs.finish(run, "stopped")
        elif run.pid and procscan.alive(run.pid, run.process_started):   # a test that wrote the run's end by hand left its stand-in
            jobs.stop_group(run.pid, grace_s=0.0)


def began(name: str, pid: int | None = None) -> jobs.Run:
    """Agent ``name`` as a job of kind `agent` with a run begun for the process ``pid`` (this test's own by default): what a run that
    is going has in the store, for a test that writes its record by hand."""
    job = jobs.save(jobs.Job(kind=agent_job_record.KIND, argv=("stand-in",), id=name))
    return jobs.begin(job, pid=os.getpid() if pid is None else pid)


def killed(name: str) -> None:
    """The runner of agent ``name`` is killed, leaving no end and no result: its run ends `failed` by the watcher and nothing settles its work."""
    run = agent_job_record.runner(name)
    assert run is not None, f"{name} has no runner to kill"
    psutil.Process(run.pid).kill()
    deadline = time.time() + 60
    while agent_job_record.alive(name) and time.time() < deadline:
        time.sleep(0.05)
    assert not agent_job_record.alive(name)


def this_process_runs(monkeypatch, name: str) -> None:
    """The agent's run goes on in this process (a test that calls `agent_job_run.run` itself): its stand-in's run ends and this process's is the
    next, and `stop` is given it as the runner: it ends the run and signals this process, as it would the runner, and finds it still ending."""
    STOP_RUN(agent_job_record.runner(name), grace_s=0.0)
    began(name)

    def stop_run(run, *, reason="", **_more):
        ended = jobs.finish(run, "stopped", reason)
        os.kill(os.getpid(), signal.SIGTERM)
        return ended

    monkeypatch.setattr(agent_jobs.jobs, "stop_run", stop_run)


def said(capsys) -> str:
    seen = capsys.readouterr()
    return seen.out + seen.err


def started(*words: str, checked: bool = False, tree: bool = False, resumes: int = 0) -> int:
    """`poolhouse job start` on ``words``; unless ``checked``, of one attempt (``resumes`` more where it is broken off) with no self-check,
    which is what a test of a single run reads; unless ``tree``, editing the project folder itself, which is where the tests of a run read what it
    changed."""
    plain = () if checked else ("--no-review", "--resumes", str(resumes))
    return job_cli.main(["start", *words, *plain, *(() if tree else ("--in-place",))])


def came_of(name: str) -> dict:
    """What the run of agent ``name`` left as its result, with ``state``: the one word for how it ended."""
    return {**agent_job_record.result(name), "state": agent_job_record.ended_as(name)}


def agent_names(node, lead):
    return [a.name for a in node.session(lead).agents() if a.parent == lead.name]
