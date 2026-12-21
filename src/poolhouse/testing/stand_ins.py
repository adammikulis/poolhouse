"""Stand-ins for what is not ours: a child process, and a privacy detector."""

from __future__ import annotations

import threading
from dataclasses import dataclass

__all__ = ["FakeDetector", "FakePopen"]


class FakePopen:
    """A `subprocess.Popen` that runs until it is signalled, recording what it was sent (``-1``: ``terminate``)."""

    pid = 2**30 + 7  # no process has it: a runner lists the tree under a pid before it stops it

    def __init__(self) -> None:
        self._done = threading.Event()
        self.signals: list[int] = []

    def wait(self, timeout: float | None = None) -> int:
        self._done.wait(timeout)
        return 0

    def poll(self) -> int | None:
        return 0 if self._done.is_set() else None

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)
        self._done.set()

    def terminate(self) -> None:
        self.signals.append(-1)
        self._done.set()

    def kill(self) -> None:
        self._done.set()


@dataclass
class _Hit:
    entity_type: str
    score: float
    start: int
    end: int


class FakeDetector:
    """A privacy detector (presidio's ``analyze``) that reads one name as a person and nothing else."""

    def __init__(self, person: str) -> None:
        self.person = person

    def analyze(self, text: str, language: str) -> list[_Hit]:
        at = text.find(self.person)
        return [_Hit("PERSON", 0.9, at, at + len(self.person))] if at >= 0 else []
