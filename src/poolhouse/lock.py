"""One runner at a time, without anybody hand-writing a waiter.

Two measurements sharing a GPU produce timings that belong to neither, so a second run has
to wait for the first. The obvious way to arrange that by hand is a shell loop:

    until ! pgrep -f "python -m poolhouse.bench"; do sleep 20; done; <the real command>

which cannot work, and fails silently rather than loudly: the waiting shell's own command
line contains the pattern, so `pgrep -f` matches the waiter itself, the condition is
permanently true, and the loop spins for the life of the machine. Two of them sat there for
an afternoon and the work queued behind them -- a draft-head comparison -- simply never ran.
Nothing announced it. The log file was never created.

So the waiting belongs to the program that knows it must not overlap, not to whoever is
calling it. `only_one` takes an exclusive lock on a file; a second caller either waits for
it or is refused, and either way says so.

The lock is `flock` on POSIX and `msvcrt.locking` (`LockFile`) on Windows, chosen when the
lock is taken rather than when this module is imported, so the module loads on either and a
test on one can stand in for the other. Both release the lock when the holder's handle
closes -- including when the holder dies -- which is what makes a stale lock file harmless.
The one difference worth knowing: a `LockFile` region is *mandatory*, so a byte another
process has locked cannot even be read. The pid is written at offset 0 for a person looking
at a stalled machine to see, so the byte that is locked is one far past it.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from poolhouse import private_path, win32

__all__ = ["Busy", "held", "held_by", "only_one", "release", "rewriting", "take"]

#: The byte locked on Windows. Past any pid text, so a reader is never refused by the lock.
_LOCKED_BYTE = 1 << 30
PROBE_GRACE_S = 1.0
"""How long an attempt that must not wait still tries while the lock may be held only by somebody asking who holds it: a loaded computer
sets an asker aside for longer than a tenth of a second, and an exclusive holder is told apart at once."""


class Busy(RuntimeError):
    """Somebody else holds the lock and we were told not to wait."""


# -- the two ways of holding a byte -----------------------------------------------------
def _fileno(handle: Any) -> int:
    return handle if isinstance(handle, int) else handle.fileno()


def _windows():
    import msvcrt
    return msvcrt


def windows_handle(fd: int) -> int:
    """Return the native handle for a CRT descriptor used by Windows file locks."""
    return _windows().get_osfhandle(fd)


def take(handle: Any, *, shared: bool = False) -> bool:
    """Take the lock on an open file without waiting.

    True when it is held now, False when somebody else has it. ``handle`` is a file
    descriptor or anything with ``fileno()``. A shared lock keeps out only an exclusive
    one; Windows has no shared lock, so there it is exclusive.
    """
    handle = _fileno(handle)
    if sys.platform == "win32":
        msvcrt = _windows()

        os.lseek(handle, _LOCKED_BYTE, os.SEEK_SET)
        try:
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            # EACCES is what LockFile's refusal comes back as; EDEADLOCK is what the
            # blocking mode would say, and is kept in case a fake or a future runtime does.
            if exc.errno in (errno.EACCES, errno.EAGAIN, getattr(errno, "EDEADLOCK", 36)):
                return False
            raise
    import fcntl

    try:
        fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            return False
        raise


def release(handle: Any) -> None:
    """Give back the lock taken on an open file by `take`."""
    handle = _fileno(handle)
    if sys.platform == "win32":
        msvcrt = _windows()

        os.lseek(handle, _LOCKED_BYTE, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle, fcntl.LOCK_UN)


def _claim(handle: int) -> bool:
    """Take the exclusive lock unless somebody holds it. `held_by` takes a shared one for the instant it asks, which keeps an exclusive
    one out too: that asker is waited out, for at most `PROBE_GRACE_S`. Windows has no shared lock to tell the two apart, so there every
    refusal is tried again for that long."""
    until = time.monotonic() + PROBE_GRACE_S
    while not take(handle):
        if sys.platform != "win32":
            if not take(handle, shared=True):
                return False     # an exclusive holder
            release(handle)
        if time.monotonic() > until:
            return False
        time.sleep(0.002)
    return True


def _open(path: Path, *, create: bool, mode: int = 0o644) -> int:
    """Open the lock file `path` read-write; never through a symlink, and only a regular file this account owns."""
    handle = os.open(path, os.O_RDWR | (os.O_CREAT if create else 0) | getattr(os, "O_NOFOLLOW", 0), mode)
    info = os.fstat(handle)
    if not stat.S_ISREG(info.st_mode) or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
        os.close(handle)
        raise PermissionError(f"{path} is not a lock file this account owns")
    return handle


def _holder(handle: int) -> str:
    """Who has it, as written at offset 0, with every character outside printable ASCII shown as ``?``. ``os.pread`` does not exist on Windows."""
    os.lseek(handle, 0, os.SEEK_SET)
    try:
        text = os.read(handle, 512).decode("utf-8", "replace").strip()
    except OSError:
        return "somebody"
    return re.sub(r"[^\x20-\x7e]", "?", text) or "somebody"


def _write_holder(handle: int, note: str) -> None:
    os.ftruncate(handle, 0)
    os.lseek(handle, 0, os.SEEK_SET)
    os.write(handle, f"pid {os.getpid()} {note}".strip().encode())


@contextmanager
def only_one(what: str | Path, *, wait: bool = True, timeout: float = 0.0,
             announce=print, note: str = "") -> Iterator[Path]:
    """Hold `what` exclusively for the block, so two of these never run at once.

    `wait=False` raises `Busy` instead of waiting. `timeout` bounds the wait in seconds; 0
    waits as long as it takes. The holder's pid is written into the file so a person looking
    at a stalled machine can see who has it, and it is announced rather than waited on
    silently -- a wait nobody can see is indistinguishable from a hang. `note` follows the
    pid, saying what the holder is doing.
    A waiter tries again after 20 ms, doubling up to 0.5 s.
    """
    path = Path(what).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = _open(path, create=True)
    began, told, taken, tries = time.monotonic(), False, False, 0
    try:
        while not _claim(handle):
            held = _holder(handle)
            if not wait:
                raise Busy(f"{path} is held by {held}")
            if not told:
                announce(f"waiting for {path.name}, held by {held}")
                told = True
            if timeout and time.monotonic() - began > timeout:
                raise Busy(f"{path} still held by {held} after {timeout:.0f}s")
            time.sleep(min(0.5, 0.02 * 2 ** tries))
            tries += 1
        taken = True
        _write_holder(handle, note)
        yield path
    finally:
        # Only the holder cleans up: a refused attempt used to truncate the holder's pid on
        # its way out, so the next asker saw "held by somebody" (found 2026-09-02).
        try:
            if taken:
                os.ftruncate(handle, 0)
                release(handle)
        finally:
            os.close(handle)


@contextmanager
def held(path: str | Path, *, shared: bool = False, check=None, announce=None, note="") -> Iterator[None]:
    """Hold ``path`` exclusively or shared; trusted ``check`` may cancel admission.

    It runs before each kernel attempt and after acquisition, inside owned cleanup.
    Raise to cancel; return values are ignored.
    """
    target = Path(path)
    if shared and note:
        raise ValueError("a shared lock cannot record an exclusive holder")
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = _open(target, create=True, mode=0o600)
    try:
        if check is not None:
            check()
        told = False
        while not take(handle, shared=shared):
            if announce is not None and not told:
                announce(f"waiting for {target.name}, held by {_holder(handle)}")
                told = True
            time.sleep(0.005)
            if check is not None:
                check()
        try:
            if check is not None:
                check()
            if note:
                _write_holder(handle, note)
            yield
        finally:
            try:
                if note:
                    os.ftruncate(handle, 0)
            finally:
                release(handle)
    finally:
        os.close(handle)


@contextmanager
def rewriting(path: str | Path, *, timeout: float = 10.0) -> Iterator[Path]:
    """Hold ``<path>.lock`` for a read-modify-write of the file ``path``, so two processes
    changing it take turns instead of one losing its change. Raises `Busy` after ``timeout``."""
    target = Path(path)
    if private_path.windows_mount(target.parent):
        raise OSError(f"{target.parent} is on a Windows drive mounted into WSL, where file locks and "
                      "permissions do not work; move POOLHOUSE_HOME onto the Linux filesystem")
    with only_one(target.with_name(target.name + ".lock"), timeout=timeout, announce=lambda _m: None):
        yield target


def held_by(what: str | Path) -> str:
    """Who holds the lock on ``what``, as `only_one` records it, or "" when nobody does.

    Asked without waiting and without disturbing the record, so a holder's pid survives
    being asked about; nothing is created, and a file that is missing or is not an owned
    regular file has no holder.
    """
    path = Path(what).expanduser()
    try:
        handle = _open(path, create=False)
    except OSError:
        return ""
    try:
        if not take(handle, shared=True):   # shared: two askers never see each other as a holder
            return _holder(handle)
        release(handle)
        return ""
    finally:
        os.close(handle)


def pid_alive(pid: int, started: float | None = None, tolerance: float = 0.0) -> bool:
    """Whether a process is running here. Asked, never assumed. With ``started`` (seconds since the epoch) it must also be the process
    that started then, give or take ``tolerance``: a recycled pid is somebody else."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        running = win32.process_alive(pid)  # os.kill(pid, 0) is CTRL_C_EVENT there, not a probe
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            running = True   # it exists; it belongs to somebody else
        except OSError:
            return False
        else:
            running = not _exited(pid)
    if not running or started is None:
        return running
    import psutil

    try:
        return abs(psutil.Process(pid).create_time() - started) <= tolerance
    except psutil.Error:
        return False


def _exited(pid: int) -> bool:
    """Whether ``pid`` has exited and waits only for its parent to collect it."""
    import psutil

    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
    except psutil.Error:
        return False

# probe: selects what pull request 474 selected; reverted before review
