"""Processes that outlive what started them or the runtime they run: finding them, saying how to end them, and ending the ones that are safe to end.

Every process Poolhouse or a test starts has an owner and ends with it. This is the check of that rule, from the process list (`procscan`) alone:

* a node or node supervisor on a state folder in the operating system's temporary area is a test's (or an experiment's) and must go with it:
  it is a stray when the process that owns it (`--parent-pid`) has exited, when its state folder is gone, or when it has run for `STRAY_AFTER_S`;
* a node left with no supervisor above it (its supervisor was killed) is a stray;
* a process that runs from a runtime other than the selected one, `STRAY_AFTER_S` after the selected one was verified, is a stray: the
  services among them are restarted by `poolhouse.runtime_retire`, the work among them (an agent's run, a hold) ends by itself and is a stray
  only after `WORKING_AFTER_S`.

The same scan serves the daily check `no-stale-processes`, `poolhouse runtime ensure` (which retires what is older) and the test runs (which fail on
a process they left).
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import psutil

from poolhouse import node_health, procscan, runtime, runtime_age, runtime_store

__all__ = ["OWNER_FLAG", "STRAY_AFTER_S", "WORKING_AFTER_S", "Stray", "descendants_alive", "in_group", "older_runtime", "owned_by", "scan", "stop",
           "working"]

OWNER_FLAG = "--parent-pid"
"""The argument of a node supervisor that names the process which owns it (`poolhouse.node_supervise.supervise`)."""
STRAY_AFTER_S = 3600.0
WORKING_AFTER_S = 24 * 3600.0
GRACE_S = 10.0
"""How long a process asked to stop has to go before it is forced to."""
SUPERVISOR = ("-m", "poolhouse.node_launch", "supervise")
WORKING = (("poolhouse.agent_task_run",), ("poolhouse.agent_tasks", "cards", "run"), ("poolhouse.serve.cli", "hold"),
           ("poolhouse.schedule.cli", "hold"))
"""The commands whose work ends by itself: an agent's run, the card runner (which starts again on new code between cards) and a hold."""
Row = tuple[int, int, float, tuple[str, ...]]
"""A process as (pid, parent pid, start time in epoch seconds, command line)."""


@dataclass(frozen=True)
class Stray:
    """One process that should not be running, why, and how to end it."""

    pid: int
    kind: str
    why: str
    ends: str
    argv: tuple[str, ...] = ()
    safe: bool = False
    """Whether it may be signalled by `stop`: a test's node or supervisor, never a service that holds a store."""

    def line(self) -> str:
        return f"pid {self.pid} ({self.kind}): {self.why}; end it with `{self.ends}`"


def rows() -> list[Row]:
    """Every readable process of this user but this one, as (pid, parent, start, command line)."""
    out = []
    for _proc, info in procscan.readable(["pid", "ppid", "create_time", "cmdline"]):
        argv = tuple(info.get("cmdline") or ())
        if argv and info["pid"] != os.getpid():
            out.append((int(info["pid"]), int(info.get("ppid") or 0), float(info["create_time"]), argv))
    return out


def _follows(argv: tuple[str, ...], words: tuple[str, ...]) -> bool:
    return any(argv[i : i + len(words)] == words for i in range(len(argv)))


def state_of(argv: tuple[str, ...]) -> Path | None:
    """The state folder of a node supervisor (``-m poolhouse.node_launch supervise --state DIR``) or a node (``poolhouse-node run --state DIR``)."""
    supervisor = _follows(argv, SUPERVISOR)
    node = len(argv) > 2 and Path(argv[0]).name.lower().startswith(("poolhouse-node", "poolhouse")) and argv[1] == "run"
    if (supervisor or node) and "--state" in argv[:-1]:
        return Path(argv[argv.index("--state") + 1])
    return None


def owner_of(argv: tuple[str, ...]) -> int | None:
    """The process that owns the supervisor ``argv`` (its `--parent-pid`), or None when it names none."""
    if OWNER_FLAG in argv[:-1] and argv[argv.index(OWNER_FLAG) + 1].isdigit():
        return int(argv[argv.index(OWNER_FLAG) + 1]) or None
    return None


def temporary_areas() -> tuple[Path, ...]:
    """The folders the operating system keeps temporary things in: where a test's or an experiment's state lives."""
    return tuple({Path(os.path.realpath(each)) for each in (tempfile.gettempdir(), "/tmp", "/var/tmp") if os.path.isdir(each)})


def is_temporary(path: Path) -> bool:
    where = Path(os.path.realpath(path))
    return any(where.is_relative_to(area) for area in temporary_areas())


def runtime_tree_of(argv: tuple[str, ...], trees: Iterable[Path]) -> Path | None:
    """The runtime tree the program of ``argv`` runs from, or None when it runs from none."""
    if not argv:
        return None
    program = os.path.normcase(argv[0])
    for tree in trees:
        if program.startswith(os.path.normcase(str(tree)) + os.sep):
            return tree
    return None


def older_runtime(argv: tuple[str, ...], prefix: Path) -> bool:
    """Whether the program of ``argv`` runs from a runtime tree other than ``prefix``."""
    tree = runtime_tree_of(argv, runtime_store.trees())
    return tree is not None and os.path.realpath(tree) != os.path.realpath(prefix)


def working(argv: tuple[str, ...]) -> bool:
    """Whether ``argv`` is work that ends by itself (`WORKING`)."""
    return any(_follows(argv, words) for words in WORKING)


def _age(now: float, started: float) -> str:
    seconds = max(now - started, 0)
    return f"{seconds / 86400:.1f} days" if seconds >= 86400 else f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def _temporary_node(row: Row, live: set[int], now: float, grace_s: float, default: Path) -> Stray | None:
    pid, parent, started, argv = row
    state = state_of(argv)
    if state is None or os.path.realpath(state) == os.path.realpath(default) or not is_temporary(state):
        return None
    supervisor = _follows(argv, SUPERVISOR)
    kind = "supervisor" if supervisor else "node"
    stop = f"kill {pid}"
    if (owner := owner_of(argv)) and owner not in live:
        return Stray(pid, f"test {kind}", f"its owner, process {owner}, has exited", stop, argv, True)
    if not supervisor and (parent <= 1 or parent not in live):
        return Stray(pid, "test node", "its supervisor has gone, so nothing restarts it or ends it", stop, argv, True)
    if not state.exists():
        return Stray(pid, f"test {kind}", f"its state folder {state} is gone", stop, argv, True)
    if now - started >= grace_s:
        return Stray(pid, f"test {kind}", f"it has run on temporary state {state} for {_age(now, started)} and owns nothing there that outlives a test",
                     stop, argv, True)
    return None


def _older(row: Row, trees: list[Path], prefix: Path | None, verified: float, now: float, after_s: float, working_s: float) -> Stray | None:
    pid, _parent, started, argv = row
    tree = runtime_tree_of(argv, trees)
    if tree is None or prefix is None or os.path.realpath(tree) == os.path.realpath(prefix) or verified <= 0:
        return None
    if now - verified < (working_s if working(argv) else after_s):
        return None
    module = next((word for word in argv if word.startswith("poolhouse.")), Path(argv[0]).name)
    if module == "poolhouse.cli.daemon" and "--port" in argv[:-1]:
        how = "poolhouse runtime restart-host --port " + argv[argv.index("--port") + 1]
    elif module == "poolhouse.node_launch" or "broker" in argv:   # the node's supervisor and the broker are replaced by `ensure`, never killed
        how = "poolhouse runtime ensure"
    else:
        how = f"kill {pid}"
    return Stray(pid, "older runtime", f"{module} began {_age(now, started)} ago on runtime {tree.parent.name[:7]}, and the selected runtime {prefix.parent.name[:7]} "
                 f"was verified {_age(now, verified)} ago", how, argv)


def scan(*, procs: list[Row] | None = None, now: float | None = None, temp_after_s: float = STRAY_AFTER_S, older_after_s: float = STRAY_AFTER_S,
         working_after_s: float = WORKING_AFTER_S, default: Path | None = None, prefix: Path | None = None,
         trees: list[Path] | None = None) -> list[Stray]:
    """Every process that should not be running (see the module), oldest first. A node on temporary state may run ``temp_after_s`` without an
    owner that has gone; a process of an older runtime may run ``older_after_s`` after the selected one was verified, and its work
    (`working`) ``working_after_s``."""
    listed = rows() if procs is None else procs
    now = time.time() if now is None else now
    live = {row[0] for row in listed} | {os.getpid()}   # the list leaves this process out, which is alive
    default = default or node_health.default_state()
    prefix = prefix if prefix is not None else runtime.selection_prefix()
    verified = runtime_age.verified_at(prefix) if prefix is not None else 0.0
    known = runtime_store.trees() if trees is None else trees
    found = []
    for row in sorted(listed, key=lambda one: one[2]):
        if stray := _temporary_node(row, live, now, temp_after_s, default) or _older(row, known, prefix, verified, now, older_after_s, working_after_s):
            found.append(stray)
    return found


def stop(strays: Iterable[Stray], *, grace_s: float = GRACE_S) -> list[Stray]:
    """Ask each stray that is safe to stop to go, and force the ones that do not within ``grace_s``; the ones signalled."""
    signalled: list[tuple[Stray, psutil.Process]] = []
    for stray in strays:
        if not stray.safe:
            continue
        try:
            process = psutil.Process(stray.pid)
            if tuple(process.cmdline()) != stray.argv:   # the pid was taken by another process since the scan
                continue
            process.terminate()
        except procscan.UNREADABLE:
            continue
        signalled.append((stray, process))
    _gone, alive = psutil.wait_procs([process for _stray, process in signalled], timeout=grace_s)
    for process in alive:
        try:
            process.kill()
        except procscan.UNREADABLE:
            continue
    psutil.wait_procs(alive, timeout=grace_s)
    return [stray for stray, _process in signalled]


def descendants_alive(pid: int | None = None) -> list[psutil.Process]:
    """The processes below ``pid`` (this one by default) that are still running."""
    try:
        return [each for each in psutil.Process(pid).children(recursive=True) if each.status() != psutil.STATUS_ZOMBIE]
    except procscan.UNREADABLE:
        return []


def in_group(group: int) -> list[psutil.Process]:
    """The processes of process group ``group`` still running (POSIX; a run's own session: `poolhouse.owned_process`)."""
    if os.name != "posix":
        return []
    found = []
    for proc, info in procscan.readable(["pid", "status"]):
        try:
            if info["status"] != psutil.STATUS_ZOMBIE and os.getpgid(proc.pid) == group:
                found.append(proc)
        except (OSError, ProcessLookupError):
            continue
    return found


def owned_by(owner: int, *, procs: list[Row] | None = None) -> list[Row]:
    """The node supervisors whose owner (`--parent-pid`) is ``owner``, and the nodes of their state folders."""
    listed = rows() if procs is None else procs
    states = {os.path.realpath(state_of(argv)) for _pid, _parent, _started, argv in listed
              if owner_of(argv) == owner and _follows(argv, SUPERVISOR) and state_of(argv) is not None}
    return [row for row in listed if state_of(row[3]) is not None and os.path.realpath(state_of(row[3])) in states]
