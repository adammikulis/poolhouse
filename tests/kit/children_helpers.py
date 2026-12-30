"""Shared helpers for tests that start child processes."""

from __future__ import annotations

import subprocess

from poolhouse import strays


def cleanup_children(started: list[subprocess.Popen]) -> None:
    """Kill each child process and its descendants, then wait for them to exit."""
    for child in started:
        for each in strays.descendants_alive(child.pid):
            each.kill()
        child.kill()
        child.wait()
