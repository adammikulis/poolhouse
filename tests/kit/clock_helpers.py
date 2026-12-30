"""A test clock that can be advanced explicitly."""

from __future__ import annotations


class Clock:
    """A mock clock with a movable now attribute."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds
