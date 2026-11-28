"""What the scheduler's tests share."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from poolhouse import delegate_record
from poolhouse.schedule import execute


@pytest.fixture
def delegate_command(monkeypatch, tmp_path) -> Path:
    """PLUMBING: stands for ``poolhouse-delegate``. ``start`` names a delegate and ``stop``, taking a moment, writes the file
    this returns, after which the delegate counts as done. No delegate is started and no model is asked for."""
    stopped = tmp_path / "delegate-stopped"

    def own(_module: str, verb: str, *_words: str) -> list[str]:
        said = "print('started plumb-1 (pid 1)')" if verb == "start" else (
            f"import time, pathlib; time.sleep(0.5); pathlib.Path({str(stopped)!r}).touch()")
        return [sys.executable, "-c", said]

    monkeypatch.setattr(execute, "_own", own)
    monkeypatch.setattr(delegate_record, "state_of", lambda _name: ("done" if stopped.exists() else "working", ""))
    monkeypatch.setattr(delegate_record, "view", lambda _name: {})
    return stopped
