"""Darwin inventory of an owned, unreaped transport process group."""

from __future__ import annotations

import ctypes
import os
from types import SimpleNamespace
from typing import ClassVar


class _BSDInfo(ctypes.Structure):
    _fields_: ClassVar = [
        *[(name, ctypes.c_uint32) for name in (
            'flags', 'status', 'xstatus', 'pid', 'ppid', 'uid', 'gid', 'ruid', 'rgid',
            'svuid', 'svgid', 'reserved')],
        ('comm', ctypes.c_char * 16), ('name', ctypes.c_char * 32),
        *[(name, ctypes.c_uint32) for name in ('nfiles', 'pgid', 'jobc', 'tdev', 'tpgid')],
        ('nice', ctypes.c_int32), ('start_sec', ctypes.c_uint64), ('start_usec', ctypes.c_uint64),
    ]


class _SignalInfo(ctypes.Structure):
    _fields_: ClassVar = [('signo', ctypes.c_int), ('error', ctypes.c_int), ('code', ctypes.c_int),
                          ('pid', ctypes.c_int), ('uid', ctypes.c_uint), ('status', ctypes.c_int),
                          ('address', ctypes.c_void_p), ('value', ctypes.c_void_p), ('band', ctypes.c_long),
                          ('padding', ctypes.c_ulong * 7)]


def wait_child(pid: int):
    """Read an exited child without reaping it."""
    library = ctypes.CDLL(None, use_errno=True)
    waitid = library.waitid
    waitid.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.POINTER(_SignalInfo), ctypes.c_int]
    waitid.restype = ctypes.c_int
    result = _SignalInfo()
    if waitid(1, pid, ctypes.byref(result), 0x25) < 0:  # P_PID; WEXITED | WNOHANG | WNOWAIT
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    if result.pid not in (0, pid):
        raise OSError('the owned child could not be verified')
    return SimpleNamespace(si_pid=result.pid, si_code=result.code, si_status=result.status) if result.pid else None


def _library():
    try:
        library = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
        library.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
        library.proc_listpids.restype = ctypes.c_int
        library.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        library.proc_pidinfo.restype = ctypes.c_int
    except AttributeError:
        raise OSError('the Darwin process inventory ABI is unavailable') from None
    if ctypes.sizeof(_BSDInfo) != 136:
        raise OSError('the Darwin process inventory ABI is unavailable')
    return library


def _snapshot(library, leader: int) -> tuple[tuple[int, ...], ...]:
    capacity = 16
    while True:
        members = (ctypes.c_int * capacity)()
        size = library.proc_listpids(2, leader, members, ctypes.sizeof(members))
        if size <= 0 or size > ctypes.sizeof(members) or size % ctypes.sizeof(ctypes.c_int):
            raise OSError('the owned transport group inventory is incomplete')
        if size < ctypes.sizeof(members):
            break
        if capacity >= 262144:  # Bound an untrusted kernel reply to a 1 MiB PID buffer.
            raise OSError('the owned transport group inventory is incomplete')
        capacity *= 2
    pids = list(members)[:size // ctypes.sizeof(ctypes.c_int)]
    if leader not in pids or len(set(pids)) != len(pids) or any(pid <= 0 for pid in pids):
        raise OSError('the owned transport group inventory is invalid')
    rows = []
    for pid in sorted(pids):
        info = _BSDInfo()
        size = library.proc_pidinfo(pid, 3, 1, ctypes.byref(info), ctypes.sizeof(info))
        if (size != ctypes.sizeof(info) or info.pid != pid or info.pgid != leader
                or info.uid != os.getuid() or info.status not in {1, 2, 3, 4, 5}
                or not info.start_sec or info.start_usec >= 1_000_000
                or (pid == leader and info.ppid != os.getpid())):
            raise OSError('the owned transport group member could not be verified')
        rows.append((pid, info.pgid, info.uid, info.status, info.start_sec, info.start_usec))
    return tuple(rows)


def quiescent(process) -> bool:
    """Verify that an owned exited leader's complete group contains only zombies."""
    ended = wait_child(process.pid)
    if ended is None:
        return False
    if ended.si_pid != process.pid:
        raise OSError('the owned transport leader could not be verified')
    library = _library()
    first = _snapshot(library, process.pid)
    second = _snapshot(library, process.pid)
    held = wait_child(process.pid)
    if held != ended or first != second:
        raise OSError('the owned transport group changed during verification')
    return all(row[3] == 5 for row in second)
