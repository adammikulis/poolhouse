"""Processes that outlive what started them or the runtime they run: finding them, saying how to end them, and ending the ones that are safe to end.

Every process Poolhouse or a test starts has an owner and ends with it. This is the check of that rule, from the process list (`procscan`) alone:

* a node or node supervisor on a state folder in the operating system's temporary area is a test's and must go with it: it is a stray when its
  owner (`--parent-pid`) has exited, its supervisor has gone or its state folder is gone (`stop` ends these), or once it has run for
  `STRAY_AFTER_S` (named only: its owner may be at work);
* a process that runs from a runtime other than the selected one, `STRAY_AFTER_S` after the selected one was verified, is a stray; one that is
  working (it has a live parent or live children, so it ends with its work) is a stray after `WORKING_AFTER_S`. A job's or a lease's own
  process (`HOLDERS`) may wait days and ends with what it holds: it is never a failure, only listed where every older process is (`NOW`).

The same scan serves the daily check `no-stale-processes`, `poolhouse runtime ensure` (`poolhouse.runtime_retire`) and the test runs.
"""

from __future__ import annotations

import contextlib
import math
import os
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import psutil

from poolhouse import node_health, procscan, runtime, runtime_age, runtime_store

__all__ = ["OWNER_FLAG", "STRAY_AFTER_S", "WORKING_AFTER_S", "Limits", "Stray", "descendants_alive", "left_behind", "older_runtime", "owned_by",
           "scan", "stop"]

OWNER_FLAG = "--parent-pid"
"""The argument of a node supervisor that names the process which owns it (`poolhouse.node_supervise.supervise`)."""
STRAY_AFTER_S = 3600.0
WORKING_AFTER_S = 24 * 3600.0
GRACE_S = 10.0
"""How long a process asked to stop has to go before it is forced to."""
HOLDERS = (("poolhouse.schedule.cli", "poolhouse schedule cancel"), ("poolhouse.serve.cli", "poolhouse serve down"))
"""A job's and a lease's own process (``-m MODULE hold ID``), with the command that ends what it holds."""
HELPERS = ("multiprocessing.resource_tracker", "multiprocessing.forkserver")
"""What the interpreter starts for itself and ends with it: never something a test left running."""
SUPERVISOR = ("-m", "poolhouse.node_launch", "supervise")
Row = tuple[int, int, float, tuple[str, ...]]
"""A process as (pid, parent pid, start time in epoch seconds, command line)."""


@dataclass(frozen=True)
class Limits:
    """How long a process may run past its cause before it is a stray: a test's node, a process of an older runtime, one that is working and a
    job's or lease's own (`HOLDERS`)."""

    temporary_s: float = STRAY_AFTER_S
    older_s: float = STRAY_AFTER_S
    working_s: float = WORKING_AFTER_S
    held_s: float = math.inf


NOW = Limits(older_s=0.0, working_s=0.0, held_s=0.0)
"""Every process of an older runtime counts at once: what `runtime ensure` retires and `runtime status` lists (a test's node still gets its hour)."""


@dataclass(frozen=True)
class Stray:
    """One process that should not be running, why, and how to end it."""

    pid: int
    kind: str
    why: str
    ends: str
    argv: tuple[str, ...] = ()
    safe: bool = False
    """Whether `stop` may signal it: a test's node or supervisor whose owner, supervisor or state folder is gone. One that is only old may be
    doing somebody's work and a service holds a store: both are named, never signalled."""
    working: bool = False
    """Whether it is part of work in progress, which ends by itself."""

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
    node = len(argv) > 2 and Path(argv[0]).name.lower().startswith("poolhouse") and argv[1] == "run"
    if (supervisor or node) and "--state" in argv[:-1]:
        return Path(argv[argv.index("--state") + 1])
    return None


def owner_of(argv: tuple[str, ...]) -> int | None:
    """The process that owns the supervisor ``argv`` (its `--parent-pid`), or None when it names none."""
    if OWNER_FLAG in argv[:-1] and argv[argv.index(OWNER_FLAG) + 1].isdigit():
        return int(argv[argv.index(OWNER_FLAG) + 1]) or None
    return None


def _named_by(pid: int, state: Path) -> Path | None:
    """``state`` as the process ``pid`` names it: a relative folder is in its working directory, not ours; None when that cannot be read."""
    if state.is_absolute():
        return state
    try:
        return Path(psutil.Process(pid).cwd()) / state
    except procscan.UNREADABLE:
        return None


def _runs(pid: int, listed: set[int]) -> bool:
    """Whether the process ``pid`` is running: one whose command line cannot be read is not listed and runs all the same."""
    return pid in listed or psutil.pid_exists(pid)


def _held(argv: tuple[str, ...]) -> str:
    """The command that ends what the process holds, when it is a job's or a lease's own (`HOLDERS`); else empty."""
    for module, command in HOLDERS:
        words = ("-m", module, "hold")
        for i in range(len(argv) - len(words)):
            if argv[i : i + len(words)] == words:
                return f"{command} {argv[i + len(words)]}"
    return ""


def temporary_areas() -> tuple[Path, ...]:
    """The folders the operating system keeps temporary things in: where a test's or an experiment's state lives."""
    where = [tempfile.gettempdir(), *(each for each in ("/tmp", "/var/tmp") if Path(each).is_dir())]   # noqa: S108 -- the places a state is looked for
    return tuple({Path(os.path.realpath(each)) for each in where})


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


def _age(now: float, started: float) -> str:
    seconds = max(now - started, 0)
    return f"{seconds / 86400:.1f} days" if seconds >= 86400 else f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def _temporary_node(row: Row, live: set[int], now: float, after_s: float, default: Path) -> Stray | None:
    pid, parent, started, argv = row
    state = state_of(argv)
    state = None if state is None else _named_by(pid, state)
    if state is None or os.path.realpath(state) == os.path.realpath(default) or not is_temporary(state):
        return None
    supervisor = _follows(argv, SUPERVISOR)
    kind = "test supervisor" if supervisor else "test node"
    stop = f"kill {pid}"
    if (owner := owner_of(argv)) and not _runs(owner, live):
        return Stray(pid, kind, f"its owner, process {owner}, has exited", stop, argv, True)
    if not supervisor and (parent <= 1 or not _runs(parent, live)):
        return Stray(pid, kind, "its supervisor has gone, so nothing restarts it or ends it", stop, argv, True)
    if not state.exists():
        return Stray(pid, kind, f"its state folder {state} is gone", stop, argv, True)
    if now - started >= after_s:
        return Stray(pid, kind, f"it has run on temporary state {state} for {_age(now, started)}, longer than a test needs it", stop, argv)
    return None


def _how_to_end(pid: int, argv: tuple[str, ...]) -> str:
    """The command that ends a process of an older runtime by its own control; a service is replaced, never killed."""
    if "poolhouse.cli.daemon" in argv and "--port" in argv[:-1]:
        return "poolhouse runtime restart-host --port " + argv[argv.index("--port") + 1]
    if "poolhouse.node_launch" in argv or "broker" in argv:
        return "poolhouse runtime ensure"
    return f"kill {pid}"


def _older(row: Row, listed: list[Row], known: tuple[list[Path], Path | None, float], now: float, limits: Limits) -> Stray | None:
    pid, parent, started, argv = row
    trees, prefix, verified = known
    tree = runtime_tree_of(argv, trees)
    if tree is None or prefix is None or os.path.realpath(tree) == os.path.realpath(prefix) or verified <= 0:
        return None
    held = _held(argv)
    working = bool(held) or (parent > 1 and any(each[0] == parent for each in listed)) or any(each[1] == pid for each in listed)
    if now - verified < (limits.held_s if held else limits.working_s if working else limits.older_s):
        return None
    module = next((word for word in argv if word.startswith("poolhouse.")), Path(argv[0]).name)
    return Stray(pid, "older runtime", f"{module} began {_age(now, started)} ago on runtime {tree.parent.name[:7]}, and the selected runtime "
                 f"{prefix.parent.name[:7]} was verified {_age(now, verified)} ago", held or _how_to_end(pid, argv), argv, working=working)


def scan(*, procs: list[Row] | None = None, now: float | None = None, limits: Limits | None = None, prefix: Path | None = None,
         trees: list[Path] | None = None) -> list[Stray]:
    """Every process that should not be running (see the module), oldest first. ``procs`` limits it to those processes."""
    listed = rows() if procs is None else procs
    now, limits = time.time() if now is None else now, limits or Limits()
    live = {row[0] for row in listed} | {os.getpid()}   # the list leaves this process out, which is alive
    default = node_health.default_state()   # the device's own node, which is nobody's leftover
    prefix = prefix if prefix is not None else runtime.selection_prefix()
    known = (runtime_store.trees() if trees is None else trees, prefix, runtime_age.verified_at(prefix) if prefix is not None else 0.0)
    found = []
    for row in sorted(listed, key=lambda one: one[2]):
        if stray := _temporary_node(row, live, now, limits.temporary_s, default) or _older(row, listed, known, now, limits):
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


def owned_by(owner: int, *, procs: list[Row] | None = None) -> list[Row]:
    """The node supervisors whose owner (`--parent-pid`) is ``owner``, and the nodes of their state folders."""
    listed = rows() if procs is None else procs
    states = {os.path.realpath(state) for _pid, _parent, _started, argv in listed
              if owner_of(argv) == owner and _follows(argv, SUPERVISOR) and (state := state_of(argv)) is not None}
    return [row for row in listed if (state := state_of(row[3])) is not None and os.path.realpath(state) in states]


def _helper(process: psutil.Process) -> bool:
    try:
        return any(helper in word for word in process.cmdline() for helper in HELPERS)
    except procscan.UNREADABLE:
        return False


def left_behind(owner: int, *, grace_s: float = GRACE_S) -> list[str]:
    """Stop what the process ``owner``, a test run that is ending, started and did not end, and say what each was (`procscan.process_line`): the
    processes still running below it, and the node supervisors it owns (`--parent-pid`) with their nodes. One already on its way out is waited
    for."""
    found = {each.pid: each for each in descendants_alive(owner)}
    for row in owned_by(owner):
        try:
            found.setdefault(row[0], psutil.Process(row[0]))
        except procscan.UNREADABLE:
            continue
    _gone, running = psutil.wait_procs([each for each in found.values() if not _helper(each)], timeout=procscan.SETTLE_S)
    said = []
    for each in running:
        try:
            said.append(procscan.process_line(each))
            each.terminate()
        except procscan.UNREADABLE:
            continue
    _gone, alive = psutil.wait_procs(running, timeout=grace_s)
    for each in alive:
        with contextlib.suppress(*procscan.UNREADABLE):
            each.kill()
    return said
