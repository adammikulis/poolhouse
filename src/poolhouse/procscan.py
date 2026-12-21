"""Reading every process on the machine without a process that exits mid-scan ending the scan; asking after one, and ending a set of them.

psutil reads each process's attributes lazily. A process that exits (or that macOS will not
show) while the scan is under way raises from inside the reading: `psutil.NoSuchProcess`,
`psutil.AccessDenied`, an `OSError`, or on macOS a bare `SystemError` ("proc_cmdline ...
exception set") with the `PermissionError` chained. `psutil.process_iter(attrs)` reads the
attributes inside its own generator, so such an error escapes the caller's loop and, the
generator being spent, cannot be resumed; this module reads one process at a time instead.

Whether a pid is a live process (`alive`, `started_at`), whether a program or a folder lies inside a path (`inside`) and ending a set of
processes by asking and then by force (`end`) are each answered here once; the callers choose which processes they are asked of.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from collections.abc import Collection, Iterable
from typing import Any

import psutil

from poolhouse import win32

logger = logging.getLogger(__name__)

#: what reading one process can raise when it is gone, forbidden or half-torn-down
UNREADABLE = (psutil.Error, OSError, SystemError)

#: how long a process on its way out is given before it counts as one a test run left running
SETTLE_S = 5.0

#: how long a process asked to stop has to go before it is forced to
GRACE_S = 10.0

#: how far apart two start times of one process may be read: a record is written just after its process starts
START_TOLERANCE_S = 1.0


def readable(attrs: list[str], *, uncertain: bool = False) -> list[tuple[Any, dict]]:
    """Each process with its ``attrs`` read; one that vanished is left out.

    A process that exists but could not be read is counted and logged at debug; with
    ``uncertain`` it is kept with every attribute ``None``, for a caller (an idle proof)
    that must not mistake "unreadable" for "absent".
    """
    found: list[tuple[Any, dict]] = []
    unreadable = 0
    for proc in psutil.process_iter():
        try:
            found.append((proc, proc.as_dict(attrs)))
        except psutil.NoSuchProcess:
            continue
        except UNREADABLE:
            unreadable += 1
            if uncertain:
                found.append((proc, dict.fromkeys(attrs)))
    if unreadable:
        logger.debug("%d process(es) could not be read during the scan", unreadable)
    return found


def alive(pid: int | None, started: float | None = None, *, tolerance: float = START_TOLERANCE_S, reap: bool = False) -> bool:
    """Whether ``pid`` is a process that is running. Asked, never assumed: one that has exited and waits only for its parent to collect it is
    not, and one this user may not inspect is (it exists, and belongs to somebody else).

    With ``started`` (seconds since the epoch) it must also be the process that began then, give or take ``tolerance``: a pid is reused once its
    process ends, and nothing is signalled on a number alone. That is asked first, so a number that now names another process is neither
    probed nor collected. With ``reap`` a child of this process that has exited is collected on the way.
    """
    if not pid or pid <= 0:
        return False
    if started is not None and not _began(pid, started, tolerance):
        return False
    if reap and os.name == "posix":
        with contextlib.suppress(OSError, OverflowError, ValueError):    # not a child of this process
            if os.waitpid(pid, os.WNOHANG)[0]:
                return False
    if sys.platform == "win32":
        return win32.process_alive(pid)    # os.kill(pid, 0) is CTRL_C_EVENT there, not a probe
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True    # it exists; it belongs to somebody else
    except (OSError, OverflowError):
        return False
    return not _exited(pid)


def _began(pid: int, started: float, tolerance: float) -> bool:
    """Whether ``pid`` is the process that began at ``started``, give or take ``tolerance``."""
    try:
        return abs(psutil.Process(pid).create_time() - started) <= tolerance
    except psutil.Error:
        return False


def _exited(pid: int) -> bool:
    """Whether ``pid`` has exited and waits only for its parent to collect it."""
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
    except psutil.Error:    # one this user may not inspect: it runs
        return False


def started_at(pid: int | None) -> float | None:
    """When ``pid`` started, in seconds since the epoch, or None when it is not running."""
    if not alive(pid):
        return None
    try:
        return float(psutil.Process(pid).create_time())
    except psutil.Error:
        return None


def under(value: str | None, base: str) -> bool:
    """Whether ``value`` is ``base`` or a path inside it."""
    return bool(value) and (value == base or str(value).startswith(base + os.sep))


def inside(path: os.PathLike | str, fields: Iterable[str] = ("exe", "cwd", "cmdline"), *, apart: Collection[int] = ()) -> list[int]:
    """The pids of the processes, ``apart`` aside, that have ``path`` or something inside it in one of ``fields``: ``exe`` (the executable),
    ``cwd`` (the working directory), ``cmdline`` (any word of the command line) or ``program`` (its first word). ``path`` is taken as
    written and as resolved."""
    bases = {str(path), os.path.realpath(path)}
    fields = tuple(fields)
    attrs = sorted({"cmdline" if each == "program" else each for each in fields})
    found = []
    for proc, info in readable(attrs):
        command = info.get("cmdline") or []
        words = [word for each in fields for word in (command if each == "cmdline" else command[:1] if each == "program" else [info.get(each) or ""])]
        if proc.pid not in apart and any(under(word, base) for word in words for base in bases):
            found.append(int(proc.pid))
    return found


def end(procs: Iterable[psutil.Process | int], grace_s: float = GRACE_S) -> list[psutil.Process]:
    """Ask each of ``procs`` (processes, or pids) to stop, give them ``grace_s`` to, and force the ones that have not; the processes that were
    signalled. One that is gone, or that may not be signalled, is left out. psutil refuses a pid that another process has taken since the
    process was listed, so a recycled number is never signalled."""
    signalled: list[psutil.Process] = []
    for each in procs:
        try:
            process = psutil.Process(each) if isinstance(each, int) else each
            process.terminate()
        except UNREADABLE:
            continue
        signalled.append(process)
    _gone, left = psutil.wait_procs(signalled, timeout=grace_s)
    for process in left:
        with contextlib.suppress(*UNREADABLE):
            process.kill()
    psutil.wait_procs(left, timeout=grace_s)
    return signalled



def in_group(group: int) -> list[Any]:
    """The processes of process group ``group`` still running (POSIX; a run's own session: `poolhouse.owned_process`)."""
    if os.name != "posix":
        return []
    found = []
    for proc, info in readable(["status"]):
        try:
            if info["status"] != psutil.STATUS_ZOMBIE and os.getpgid(proc.pid) == group:
                found.append(proc)
        except OSError:
            continue
    return found


def process_line(process: Any) -> str:
    """``process``'s pid and command line, and the test that started it when one did (`PYTEST_CURRENT_TEST`, which it inherited)."""
    said = f"{process.pid} {' '.join(process.cmdline())[:140]}"
    try:
        test = process.environ().get("PYTEST_CURRENT_TEST", "")
    except UNREADABLE:
        test = ""
    return f"{said} [started in {test}]" if test else said


def connections(proc: Any, kind: str = "inet") -> list[Any]:
    """``proc``'s sockets, or none when the process vanished or may not be inspected."""
    try:
        return list(proc.net_connections(kind=kind))
    except UNREADABLE:
        return []
