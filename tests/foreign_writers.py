"""Telling a write under the real state root that another agent's process made from one a test made."""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

import psutil


def _served_roots() -> list[tuple[str, int]]:
    """``(root, pid)`` for every live process started with ``--root DIR``."""
    found = []
    try:
        for process in psutil.process_iter():
            try:
                argv = process.cmdline()
                if "--root" in argv[:-1]:
                    found.append((argv[argv.index("--root") + 1], process.pid))
            except (psutil.Error, OSError, SystemError):  # SystemError: macOS, a process exiting mid-read
                continue
    except (AttributeError, TypeError):  # a test replaced psutil's process type
        return []
    return found


def served_by_foreign(root: Path, rel: Path, ours: Callable[[dict], bool]) -> bool:
    """Whether ``rel`` is below a directory a live process outside this session serves with
    ``--root`` (the board daemon at ``traind``, a task daemon, any other agent's server)."""
    top = str(root / rel.parts[0]) if rel.parts else ""
    return bool(top) and any(where == top and not ours({"owner_pid": pid})
                             for where, pid in _served_roots())


class _RmProcess(ctypes.Structure):
    """RM_PROCESS_INFO of the Windows Restart Manager."""

    _fields_ = (("pid", wintypes.DWORD), ("started", wintypes.FILETIME), ("name", wintypes.WCHAR * 256),
                ("service", wintypes.WCHAR * 64), ("kind", ctypes.c_int), ("status", wintypes.ULONG),
                ("session", wintypes.DWORD), ("restartable", wintypes.BOOL))


def _windows_holders(path: str) -> set[int]:
    """The processes that have ``path`` open, from the Restart Manager. `psutil.Process.open_files` asks each process's handles
    one by one, and on Windows a handle to a pipe makes it wait without end: seconds to a minute for one process, minutes for
    the table. The Restart Manager answers for one file in milliseconds."""
    manager = ctypes.WinDLL("rstrtmgr")
    session = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(33)
    if manager.RmStartSession(ctypes.byref(session), 0, key):
        return set()
    try:
        names = (wintypes.LPCWSTR * 1)(path)
        if manager.RmRegisterResources(session, 1, names, 0, None, 0, None):
            return set()
        needed, count, reasons = wintypes.UINT(), wintypes.UINT(8), wintypes.DWORD()
        rows = (_RmProcess * 8)()
        status = manager.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), rows, ctypes.byref(reasons))
        if status == 234:                                   # ERROR_MORE_DATA
            rows = (_RmProcess * needed.value)()
            count = wintypes.UINT(needed.value)
            status = manager.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), rows, ctypes.byref(reasons))
        return {rows[i].pid for i in range(count.value)} if not status else set()
    finally:
        manager.RmEndSession(session)


def _held_on_windows(wanted: dict[str, Path], mine: set[int]) -> set[Path]:
    held: set[Path] = set()
    for name, rel in wanted.items():
        with contextlib.suppress(OSError, AttributeError):
            if _windows_holders(name) - mine:
                held.add(rel)
    return held


def held_by_foreign(root: Path, rels: list[Path]) -> set[Path]:
    """The ``rels`` some process outside this session has open right now."""
    wanted = {str(root / rel): rel for rel in rels}
    held: set[Path] = set()
    try:
        me = psutil.Process(os.getpid())
        mine = {me.pid, *(p.pid for p in me.parents()), *(p.pid for p in me.children(True))}
    except (psutil.Error, OSError, TypeError, AttributeError):
        return held
    if sys.platform == "win32":
        return _held_on_windows(wanted, mine)
    try:
        for process in psutil.process_iter():
            try:
                if process.pid in mine:
                    continue
                held.update(wanted[f.path] for f in process.open_files() if f.path in wanted)
            except (psutil.Error, OSError, SystemError):  # SystemError: macOS, a process exiting mid-read
                continue
    except (AttributeError, TypeError):  # a test replaced psutil's process type
        return held
    return held
