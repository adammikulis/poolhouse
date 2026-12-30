"""Shared test helper: run an agent and collect all events."""

from __future__ import annotations

from tests.kit.served_helpers import collect_events


def collect(agent, task: str = "go") -> list:
    """Run *agent* with *task* and return the list of events."""
    return collect_events(agent, task)