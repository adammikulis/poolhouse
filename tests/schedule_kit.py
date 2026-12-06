"""What the scheduler's tests share."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from poolhouse import agent_task_record
from poolhouse.schedule import execute


@pytest.fixture
def agent_task_command(monkeypatch, tmp_path) -> Path:
    """PLUMBING: stands for ``poolhouse-agent``. ``start`` names an agent task and ``stop``, taking a moment, writes the file
    this returns, after which the agent task counts as done. No agent task is started and no model is asked for."""
    stopped = tmp_path / "agent-task-stopped"

    def own(_module: str, verb: str, *_words: str) -> list[str]:
        said = "print('started plumb-1 (pid 1)')" if verb == "start" else (
            f"import time, pathlib; time.sleep(0.5); pathlib.Path({str(stopped)!r}).touch()")
        return [sys.executable, "-c", said]

    monkeypatch.setattr(execute, "_own", own)
    monkeypatch.setattr(agent_task_record, "state_of", lambda _name: ("done" if stopped.exists() else "working", ""))
    monkeypatch.setattr(agent_task_record, "view", lambda _name: {})
    return stopped
