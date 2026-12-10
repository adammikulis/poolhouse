"""Retire what runs on a runtime that is no longer the selected one, when `poolhouse runtime ensure` selects another.

A process that started earlier keeps running the code it started with, for days. After a switch each process of an older runtime
(`poolhouse.strays`) is dealt with by what it is: the host is replaced by its job-preserving restart (`runtime_host.restart`); the node's
supervisor by `node_launch.swap` and the broker by its own hand-over, both already asked; a test's leftover is stopped; work in progress
(an agent's run, a hold, a card runner mid-card) is left to end and is a failure of the daily check `no-stale-processes` after a day; every
other process is named with how to end it (a store writer is never killed). Last, runtimes no process uses are removed.
"""

from __future__ import annotations

from pathlib import Path

from poolhouse import runtime_host, runtime_store, strays
from poolhouse.fleet.runtime_paths import default_root
from poolhouse.log import warn

__all__ = ["retire"]

DAEMON = "poolhouse.cli.daemon"


def _port(stray: strays.Stray) -> int | None:
    argv = stray.argv
    return int(argv[argv.index("--port") + 1]) if "--port" in argv[:-1] and argv[argv.index("--port") + 1].isdigit() else None


def _root(stray: strays.Stray) -> Path | None:
    argv = stray.argv
    return Path(argv[argv.index("--root") + 1]) if "--root" in argv[:-1] else None


def _host(stray: strays.Stray) -> str:
    """Replace the host the stray is, keeping its port and root; what came of it."""
    port = _port(stray)
    if port is None:
        return f"host {stray.pid} names no port, so it is left: {stray.ends}"
    outcome = runtime_host.restart(port, _root(stray) or default_root(), wait_s=0.0)
    return f"host {stray.pid} on port {port}: {outcome.action}: {outcome.detail}"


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
