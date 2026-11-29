"""Ending a server of this machine, and seeing that its process has ended."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from poolhouse import serverkeys
from poolhouse.lock import pid_alive
from poolhouse.ownership import START_TOLERANCE_S
from poolhouse.serve import exit_guard
from poolhouse.serve.children import Children, Exit

__all__ = ["END_WAIT_S", "runs_on", "stop_server"]

END_WAIT_S = 10.0
"""How long a server that was told to stop is watched for its process to end."""


def stop_server(children: Children, port: int, pid: int | None, *, proc: Any = None, grace_s: float = 5.0) -> list[Exit]:
    """End the server on ``port`` and everything of it that is left: its process tree (waited on when ``proc`` is ours), its
    exit guard and its API key with the file it was handed in. The one way a server of this machine is stopped, the pool's
    broker's included. A ``pid`` that is not our child is signalled by that number, so a caller passes one it read from a
    record only while `ownership.same_process` holds for the record: a stored number may be anybody's by now."""
    ended = children.end(port, pid, proc=proc, grace_s=grace_s)
    exit_guard.release(pid)
    serverkeys.forget(port)
    return ended


def runs_on(entry: Mapping[str, Any]) -> int | None:
    """The pid of the server the record ``entry`` names when that process is still running after `END_WAIT_S` of watching;
    None once it has ended, or when the record names no process."""
    pid, began = entry.get("pid"), entry.get("started")
    if not isinstance(pid, int):
        return None
    until = time.monotonic() + END_WAIT_S
    while pid_alive(pid, began if isinstance(began, (int, float)) else None, START_TOLERANCE_S):
        if time.monotonic() >= until:
            return pid
        time.sleep(0.05)
    return None
