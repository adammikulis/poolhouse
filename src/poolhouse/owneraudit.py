"""The record of each use a guard made of the owner's word, and whether a person is at the session that gave it.

`poolhouse.ownerword` finds the word in the session transcript; this runs in a child of the guard that has the package's
dependencies. A use is a row of the audit log. docs/owner-word.md."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

import psutil

from poolhouse import accountroots, caller
from poolhouse.lock import only_one
from poolhouse.sandbox.confinement import confined
from poolhouse.workspace import harness_ancestry

__all__ = ["EVENT", "attended", "claim", "recent"]

EVENT = "owner-grant"
RECENT_S = 300
"""How long after a guard's use a git hook takes it for the same action."""


def attended(session: str, process: psutil.Process | None = None) -> str:
    """Why no person is taken to be at ``session``, empty when one is: the harness process a prompt of the session recorded is above
    ``process`` (default this one), and nothing in the environment it was started with says an agent started it."""
    if confined():
        return "this process runs inside a confinement"
    recorded = harness_ancestry.process_of(session)
    if recorded is None:
        return "no prompt of this session has recorded its harness process"
    pid, created = recorded
    try:
        above = (process or psutil.Process()).parents()
        harness = next((p for p in above if p.pid == pid and abs(p.create_time() - created) < 1e-3), None)
        if harness is None:
            return "the harness process of this session is not above this one"
        started = harness.environ()
    except (psutil.Error, OSError) as error:
        return f"the harness process could not be read ({type(error).__name__})"
    marker = next((name for name in caller.AGENT_MARKERS if started.get(name)), "")
    return f"an agent started this session ({marker} was set when it began)" if marker else ""


def claim(request: Mapping[str, Any]) -> str:
    """Record each use in ``request``; why one may not be made, empty when all are recorded. A use that is not reusable is spent by
    the call it was recorded for, unless that call failed (``request["failed"]``)."""
    if why := attended(str(request["session"])):
        return why
    lock = accountroots.guarded("owner-grant.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with only_one(lock, timeout=5.0, announce=lambda _: None):
        held = caller.recent(EVENT, 500)
        spent = {(r.get("said"), r.get("action"), r.get("target")) for r in held
                 if r.get("call") != request["call"] and r.get("call") not in request["failed"]}
        for use in request["uses"]:
            if not use["reusable"] and (use["said"], use["action"], use["target"]) in spent:
                return f"that request to {use['action']} {use['target']} was already used once; ask again"
        for use in request["uses"]:
            caller.record(EVENT, action=use["action"], target=use["target"], said=use["said"], words=use["words"],
                          call=request["call"], session=request["session"], agent=request["agent"])
    return ""


def recent(action: str, target: str) -> bool:
    """Whether a guard used the owner's word for ``action`` on ``target`` a moment ago."""
    since = time.time() - RECENT_S
    return any(r.get("action") == action and r.get("target") == target and r.get("at", 0) >= since
               for r in caller.recent(EVENT, 500))
