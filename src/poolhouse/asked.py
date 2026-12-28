"""A question whose answer may be long in coming or never come, such as what is in a folder the system withholds: asked on a thread of its
own, and waited for only as long as the caller says."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

PEEK_S = 0.5
"""How long a report waits for an answer it can go without."""

class Asked[Answer]:
    """The answer to ``question``, and ``unanswered`` until one has come. One asking runs at a time; with ``once`` the first answer is kept."""

    def __init__(self, question: Callable[[], Answer], unanswered: Answer, *, once: bool = False):
        self._question, self._answer, self._once = question, unanswered, once
        self._lock = threading.Lock()
        self._asking: threading.Event | None = None
        self._since, self._answered = 0.0, False

    def ask(self) -> Asked[Answer]:
        """Start asking, unless an asking is under way or the answer is kept."""
        with self._lock:
            if self._asking is None and not (self._once and self._answered):
                self._asking, self._since = threading.Event(), time.monotonic()
                threading.Thread(target=self._put, args=(self._asking,), daemon=True, name="asked").start()
        return self

    def _put(self, asked: threading.Event) -> None:
        try:
            self._answer, self._answered = self._question(), True
        finally:
            with self._lock:
                self._asking = None
            asked.set()

    def get(self, wait_s: float | None = None) -> Answer:
        """The answer, after waiting for the asking under way: ``wait_s`` seconds at most, or until it ends when None."""
        asked = self._asking
        if asked is not None:
            asked.wait(wait_s)
        return self._answer

    def waiting_s(self) -> float:
        """How long the asking under way has gone unanswered; 0 when none is."""
        return 0.0 if self._asking is None else time.monotonic() - self._since
