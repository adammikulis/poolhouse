"""The daily check `no-stale-processes`: every process Poolhouse or a test starts has an owner and ends with it, and none runs from a runtime that is
no longer the selected one (docs/agent-policy.md, section 4).

It is `ok` when `poolhouse.strays` finds nothing, and `failed`, naming each process, why it is one and how to end it, otherwise. The answer says
what the device stopped by itself in the last day (`poolhouse.strays.reap`). It is `skipped` where the computer will not list processes (in a sandbox).
"""

from __future__ import annotations

import time
from collections.abc import Callable

from poolhouse import daily_checks, strays

__all__ = ["NAME", "SHOWN", "check"]

NAME = "no-stale-processes"
SHOWN = 6
Result = tuple[str, str]


def _stopped() -> str:
    """What the device stopped by itself in the last day, to add to the answer; empty when nothing."""
    if not (rows := daily_checks.reaped(since=time.time() - 86400)):
        return ""
    shown = "; ".join(f"pid {row['pid']} ({row['program']}): {row['why']}" for row in rows[:SHOWN])
    return f"; in the last day the device stopped {len(rows)} leftover process(es): {shown}"


def check(*, scan: Callable[[], list[strays.Stray]] = strays.scan, listed: Callable[[], list[strays.Row]] = strays.rows) -> Result:
    """Whether no process is stray: see the module."""
    if not listed():
        return "skipped", "the computer lists no processes here, so none can be checked"
    found = scan()
    if not found:
        return "ok", "no process outlives its owner or runs from an older runtime" + _stopped()
    shown = "; ".join(each.line() for each in found[:SHOWN])
    more = f"; and {len(found) - SHOWN} more" if len(found) > SHOWN else ""
    return "failed", f"{len(found)} stray process(es): {shown}{more}" + _stopped()
