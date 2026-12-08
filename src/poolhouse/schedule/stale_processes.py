"""The daily check `no-stale-processes`: every process Poolhouse or a test starts has an owner and ends with it, and none runs from a runtime that is
no longer the selected one (docs/agent-policy.md, section 4).

It is `ok` when `poolhouse.strays` finds nothing, and `failed`, naming each process, why it is one and how to end it, when a test's node outlived its
owner or has run on temporary state for an hour, or a process runs from an older runtime an hour after the selected one was verified (a day for work
that ends by itself). It is `skipped` where the computer will not list processes (inside a sandbox).
"""

from __future__ import annotations

from collections.abc import Callable

from poolhouse import strays

__all__ = ["NAME", "SHOWN", "check"]

NAME = "no-stale-processes"
SHOWN = 6
Result = tuple[str, str]


def check(*, scan: Callable[[], list[strays.Stray]] = strays.scan, listed: Callable[[], list[strays.Row]] = strays.rows) -> Result:
    """Whether no process is stray: see the module."""
    if not listed():
        return "skipped", "the computer lists no processes here, so none can be checked"
    found = scan()
    if not found:
        return "ok", "no process outlives its owner or runs from an older runtime"
    shown = "; ".join(each.line() for each in found[:SHOWN])
    more = f"; and {len(found) - SHOWN} more" if len(found) > SHOWN else ""
    return "failed", f"{len(found)} stray process(es): {shown}{more}"
