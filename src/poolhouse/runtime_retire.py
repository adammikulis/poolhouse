"""Retire what runs on a runtime that is no longer the selected one, when `poolhouse runtime ensure` selects another.

A process that started earlier keeps running the code it started with, for days. After a switch each process of an older runtime
(`poolhouse.strays`) is dealt with by what it is: the host moves itself (its follow loop, `fleet.updates.follow_runtime`, waits for a
served model and its jobs, which a restart asked from here would cut); the node's supervisor is replaced by `node_launch.swap` and the
broker by its own hand-over, both already asked; a test's leftover is stopped; work in progress (an agent's run, a card runner mid-card)
and a job's or a lease's own process are left to end; every other process is named with how to end it (a store writer is never killed).
Last, runtimes no process uses are removed.
"""

from __future__ import annotations

from pathlib import Path

from poolhouse import runtime_store, strays
from poolhouse.log import warn

__all__ = ["retire"]

DAEMON = "poolhouse.cli.daemon"


def _host(stray: strays.Stray) -> str:
    """What is said of a host on an older runtime: it is not restarted from here."""
    argv = stray.argv
    port = f" on port {argv[argv.index('--port') + 1]}" if "--port" in argv[:-1] else ""
    return (f"host {stray.pid}{port} runs on the older runtime and moves itself once nothing is in the way, a served model and its jobs "
            "included")


def retire(prefix: Path, *, procs: list[strays.Row] | None = None) -> list[str]:
    """What was done about each process of a runtime older than ``prefix`` (the one just selected), one line each, then what was removed. ``procs``
    limits it to those processes (a test's own); by default every process of this user."""
    lines = []
    found = strays.scan(procs=procs, prefix=prefix, limits=strays.NOW)
    for stray in found:
        if stray.safe:
            continue
        if DAEMON in stray.argv:
            lines.append(_host(stray))
        elif stray.working:
            lines.append(f"pid {stray.pid} runs on the older runtime and ends with its work; the new code runs from its next start")
        else:
            lines.append(stray.line())
    stopped = strays.stop(found)
    lines += [f"stopped pid {each.pid}: {each.why}" for each in stopped]
    try:
        gone = runtime_store.collect({prefix})
    except OSError as exc:
        warn(f"poolhouse runtime: removing unused runtimes failed: {exc}")
        gone = []
    if gone:
        lines.append(f"removed {len(gone)} runtime(s) no process uses: " + ", ".join(each.parent.name[:7] for each in gone))
    return lines
