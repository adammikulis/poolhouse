"""What the scheduler's tests share."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from poolhouse import agent_job_record, jobfile, jobs, schedule_record as record
from poolhouse.schedule import execute


def sequence(text: str) -> str:
    """A job file of kind `sequence` whose steps are the lines of ``text``."""
    return jobfile.render(jobfile.Sequence("night", "night", tuple(line for line in text.splitlines() if line.strip())))


def ended(job: str, outcome: str = "done", **kept: object) -> None:
    """A run of the job ``job`` ends ``outcome``, as its process writes it, and ``kept`` is kept beside the job."""
    found = record.need(job)
    jobs.finish(jobs.begin(found.job, due=found.at), outcome)
    if kept:
        record.update(job, lambda side: side.update(kept))


@pytest.fixture
def agent_job_command(monkeypatch, tmp_path) -> Path:
    """PLUMBING: stands for ``poolhouse job``. ``start`` names an agent job and ``stop``, taking a moment, writes the file
    this returns, after which the agent job counts as done. No agent job is started and no model is asked for."""
    stopped = tmp_path / "agent-job-stopped"

    def own(_module: str, verb: str, *_words: str) -> list[str]:
        said = "print('started plumb-1 (pid 1)')" if verb == "start" else (
            f"import time, pathlib; time.sleep(0.5); pathlib.Path({str(stopped)!r}).touch()")
        return [sys.executable, "-c", said]

    monkeypatch.setattr(execute, "_own", own)
    monkeypatch.setattr(agent_job_record, "state_of", lambda _name: ("done" if stopped.exists() else "working", ""))
    monkeypatch.setattr(agent_job_record, "view", lambda _name: {})
    return stopped
