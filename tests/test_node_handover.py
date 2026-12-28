"""A supervisor older than the selected runtime moves its node, then hands over to a successor."""

from __future__ import annotations

import subprocess
from pathlib import Path

from poolhouse import node_launch, node_supervise, runtime_age


class Child:
    returncode = None


def watched(monkeypatch, *, older: bool) -> int | None:
    """What `_watch` answers after one cutover, for a supervisor that is or is not older than the selected runtime."""
    answers = iter([None, 7])
    moved = subprocess.CompletedProcess([], 0)
    monkeypatch.setattr(node_supervise, "_wait", lambda *_: next(answers))
    monkeypatch.setattr(node_supervise, "_cutover", lambda *_: (moved, (b"", b"")))
    monkeypatch.setattr(runtime_age, "is_older", lambda: older)
    binding = node_supervise._Cutover((), (b"", b""))
    return node_supervise._watch(Child(), Path("state"), [], binding, lambda: False)[1]


def test_an_older_supervisor_asks_for_a_successor_after_it_moves_the_node(monkeypatch):
    assert watched(monkeypatch, older=True) == node_supervise.HANDOVER


def test_a_supervisor_on_the_selected_runtime_goes_on(monkeypatch):
    assert watched(monkeypatch, older=False) == 7


def test_the_successor_is_started_with_the_same_arguments(monkeypatch):
    started = []
    monkeypatch.setattr(node_supervise, "supervise", lambda *_: node_supervise.HANDOVER)
    monkeypatch.setattr(node_launch, "_start_supervisor", lambda state, extra: started.append((state, extra)))
    assert node_launch._supervise(Path("state"), ["--lan"], 0) == 0
    assert started == [(Path("state"), ["--lan"])]


def test_a_stopped_supervisor_starts_nothing(monkeypatch):
    started = []
    monkeypatch.setattr(node_supervise, "supervise", lambda *_: 0)
    monkeypatch.setattr(node_launch, "_start_supervisor", lambda *a: started.append(a))
    assert node_launch._supervise(Path("state"), [], 0) == 0
    assert not started
