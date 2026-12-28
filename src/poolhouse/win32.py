"""The few Win32 calls the node's launcher needs, through ctypes, bound when first used so the module imports anywhere.

A process by id (`os.kill(pid, 0)` on Windows is not a probe: signal 0 is CTRL_C_EVENT), a named event to set or wait on
(the stop signal of a detached process, which has no console to send a signal to), a client handle on a named pipe
opened so that its server can not act as the caller, and an overlapped pipe end that one thread reads while another writes.
"""

from __future__ import annotations

import functools
import os
import threading
import time
from typing import Any

# Win32 access-mask constants from winnt.h; waiting on a process handle requires SYNCHRONIZE.
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
EVENT_MODIFY_STATE = 0x0002
GENERIC_READ_WRITE = 0x80000000 | 0x40000000
OPEN_EXISTING = 3
SECURITY_SQOS_PRESENT = 0x00100000
SECURITY_IDENTIFICATION = 0x00010000
ERROR_ACCESS_DENIED = 5
ERROR_PIPE_BUSY = 231
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
PIPE_GONE = (109, 232, 233)  # ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED: the other end closed
INVALID_HANDLES = (None, -1, 0xFFFFFFFFFFFFFFFF)
# how long one wait on an overlapped transfer lasts before its deadline is looked at again, so a signal is handled
WAIT_SLICE_MS = 200
# Win32 wait result constants from winbase.h; these describe handle state, not exit codes.
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258


@functools.cache
def _k32() -> Any:
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.restype, k.CloseHandle.argtypes = wintypes.BOOL, [wintypes.HANDLE]
    k.CreateEventW.restype, k.CreateEventW.argtypes = wintypes.HANDLE, [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenEventW.restype, k.OpenEventW.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.SetEvent.restype, k.SetEvent.argtypes = wintypes.BOOL, [wintypes.HANDLE]
    k.WaitForSingleObject.restype, k.WaitForSingleObject.argtypes = wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD]
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.GetNamedPipeServerProcessId.restype, k.GetNamedPipeServerProcessId.argtypes = wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    transfer = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    k.ReadFile.restype, k.ReadFile.argtypes = wintypes.BOOL, transfer
    k.WriteFile.restype, k.WriteFile.argtypes = wintypes.BOOL, transfer
    k.GetOverlappedResult.restype = wintypes.BOOL
    k.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
    k.CancelIoEx.restype, k.CancelIoEx.argtypes = wintypes.BOOL, [wintypes.HANDLE, ctypes.c_void_p]
    k.WaitForMultipleObjects.restype = wintypes.DWORD
    k.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
    k.PeekNamedPipe.restype = wintypes.BOOL
    k.PeekNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    k.WaitNamedPipeW.restype, k.WaitNamedPipeW.argtypes = wintypes.BOOL, [wintypes.LPCWSTR, wintypes.DWORD]
    return k


@functools.cache
def _overlapped_type() -> Any:
    import ctypes
    from ctypes import wintypes

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t), ("offset", wintypes.DWORD),  # noqa: RUF012
                    ("offset_high", wintypes.DWORD), ("event", wintypes.HANDLE)]

    return Overlapped


def _last_error() -> int:
    import ctypes

    return ctypes.get_last_error()  # type: ignore[attr-defined]


def process_alive(pid: int) -> bool:
    """Whether a process with this id is running. One this user may not inspect exists."""
    if pid <= 0:
        return False
    k = _k32()
    handle = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
    if not handle:
        return _last_error() == ERROR_ACCESS_DENIED
    try:
        # A process handle is signaled when it exits, even when its exit code is STILL_ACTIVE (259).
        result = k.WaitForSingleObject(handle, 0)
        if result == WAIT_OBJECT_0:
            return False
        if result == WAIT_TIMEOUT:
            return True
        raise OSError(_last_error(), f"cannot inspect process wait state ({result})")
    finally:
        k.CloseHandle(handle)


class Event:
    """A named manual-reset event, created by the process that waits for it."""

    def __init__(self, name: str) -> None:
        self._handle = _k32().CreateEventW(None, True, False, name)
        if not self._handle:
            raise OSError(_last_error(), f"cannot create the event {name}")

    def is_set(self) -> bool:
        return _k32().WaitForSingleObject(self._handle, 0) == WAIT_OBJECT_0

    def close(self) -> None:
        if self._handle:
            _k32().CloseHandle(self._handle)
            self._handle = None


def signal_event(name: str) -> bool:
    """Set the event called ``name``; False when no process holds it."""
    k = _k32()
    handle = k.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not handle:
        return False
    try:
        return bool(k.SetEvent(handle))
    finally:
        k.CloseHandle(handle)


def open_pipe(name: str) -> Any:
    """A binary read-write file on the named pipe, opened at identification level; OSError when nothing serves it.

    Raises `OSError` with ``winerror`` 231 when every instance is busy, which a caller may retry.
    """
    import msvcrt

    handle = _k32().CreateFileW(name, GENERIC_READ_WRITE, 0, None, OPEN_EXISTING, SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, None)
    if handle in INVALID_HANDLES:
        code = _last_error()
        raise OSError(0, f"cannot open {name}", None, code)
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY), "r+b", buffering=0)  # type: ignore[attr-defined]


def pipe_server_pid(pipe: Any) -> int:
    """The process serving this connected named pipe, as reported by Windows."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    pid = wintypes.DWORD()
    if not _k32().GetNamedPipeServerProcessId(msvcrt.get_osfhandle(pipe.fileno()), ctypes.byref(pid)) or not pid.value:
        raise OSError(_last_error(), "cannot identify the named-pipe server")
    return int(pid.value)


class OverlappedPipe:
    """One end of a named pipe whose handle was opened overlapped: a read and a write may be in flight at once, each gives up after
    its time, and `cancel`, from any thread, ends both. A read after the other end closed, or after `cancel`, returns 0; a write then
    raises `BrokenPipeError`."""

    def __init__(self, handle: int) -> None:
        self._handle = handle
        self._cancel = _k32().CreateEventW(None, True, False, None)
        if not self._cancel:
            raise OSError(_last_error(), "cannot create the cancel event")
        self._users = 0
        self._closed = self._cancelled = False
        self._idle = threading.Condition()

    def read(self, view: memoryview, timeout: float | None) -> int:
        import ctypes

        first = ctypes.c_char.from_buffer(view)  # the address of ``view``, which stays exported while ``first`` lives
        try:
            return self._transfer(_k32().ReadFile, ctypes.byref(first), len(view), timeout)
        except BrokenPipeError:
            return 0

    def write(self, view: memoryview, timeout: float | None) -> int:
        return self._transfer(_k32().WriteFile, bytes(view), len(view), timeout)

    def _transfer(self, call: Any, buffer: Any, size: int, timeout: float | None) -> int:
        import ctypes
        from ctypes import wintypes

        k = _k32()
        with self._idle:
            if self._closed or self._cancelled:
                raise BrokenPipeError("the pipe was closed here")
            self._users += 1
        event = k.CreateEventW(None, True, False, None)
        try:
            at, done = _overlapped_type()(event=event), wintypes.DWORD()
            pending = not call(self._handle, buffer, size, None, ctypes.byref(at))
            if pending:
                code = _last_error()
                if code != ERROR_IO_PENDING:
                    raise self._failure(code)
            try:
                late = self._await(event, timeout) if pending else None
            finally:
                # however the wait ended, an interrupt included: the system must be done with ``at`` and ``buffer`` before they are freed
                if pending:
                    k.CancelIoEx(self._handle, ctypes.byref(at))  # nothing to cancel once it has completed
                finished = k.GetOverlappedResult(self._handle, ctypes.byref(at), ctypes.byref(done), True)
            if finished and (done.value or late is None):
                return done.value
            raise late or self._failure(_last_error())
        finally:
            k.CloseHandle(event)
            with self._idle:
                self._users -= 1
                self._idle.notify_all()

    def _await(self, event: Any, timeout: float | None) -> Exception | None:
        """Wait until the transfer that signals ``event`` ends: None, or, when it is cancelled or late, what to raise if it moved
        nothing."""
        from ctypes import wintypes

        k = _k32()
        handles = (wintypes.HANDLE * 2)(event, self._cancel)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            result = k.WaitForMultipleObjects(2, handles, False, WAIT_SLICE_MS)
            if result == WAIT_OBJECT_0:
                return None
            if result == WAIT_OBJECT_0 + 1:
                return BrokenPipeError("the pipe was closed here")
            if result != WAIT_TIMEOUT:
                return OSError(_last_error(), f"cannot wait for the pipe ({result})")
            if deadline is not None and time.monotonic() >= deadline:
                return TimeoutError("the pipe moved nothing in time")

    def _failure(self, code: int) -> OSError:
        return BrokenPipeError("the other end of the pipe closed") if code in PIPE_GONE else OSError(0, "the pipe failed", None, code)

    def gone(self) -> bool:
        """Whether the other end has closed, or this one was cancelled; nothing is read."""
        with self._idle:
            if self._closed or self._cancelled:
                return True
            return not _k32().PeekNamedPipe(self._handle, None, 0, None, None, None) and _last_error() in PIPE_GONE

    def cancel(self) -> None:
        with self._idle:
            if not self._closed:
                self._cancelled = True
                _k32().SetEvent(self._cancel)

    def close(self) -> None:
        """Cancel, wait for the transfers in flight to end, and close the handle."""
        self.cancel()
        with self._idle:
            if self._closed:
                return
            self._closed = True
            self._idle.wait_for(lambda: not self._users)
        _k32().CloseHandle(self._handle)
        _k32().CloseHandle(self._cancel)


def open_overlapped_pipe(name: str, timeout: float) -> OverlappedPipe:
    """A client end of the named pipe ``name``, opened overlapped at identification level; a busy pipe is retried for ``timeout``."""
    k, until = _k32(), time.monotonic() + timeout
    while True:
        handle = k.CreateFileW(name, GENERIC_READ_WRITE, 0, None, OPEN_EXISTING,
                               FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, None)
        if handle not in INVALID_HANDLES:
            return OverlappedPipe(handle)
        code = _last_error()
        if code != ERROR_PIPE_BUSY or time.monotonic() > until:
            raise OSError(0, f"cannot open {name}", None, code)
        k.WaitNamedPipeW(name, WAIT_SLICE_MS)
