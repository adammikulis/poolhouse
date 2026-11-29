"""Windows job objects for owned process trees."""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import ClassVar

from poolhouse import owned_winlaunch


class _BasicLimit(ctypes.Structure):
    _fields_: ClassVar = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_: ClassVar = [(name, ctypes.c_ulonglong) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount",
                 "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimit(ctypes.Structure):
    _fields_: ClassVar = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _kernel():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    api.CreateJobObjectW.restype = wintypes.HANDLE
    api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    api.SetInformationJobObject.restype = wintypes.BOOL
    api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    api.TerminateJobObject.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


def _check(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return ok


def _job(api):
    handle = _check(api.CreateJobObjectW(None, None))
    limits = _ExtendedLimit()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    configured = False
    try:
        _check(api.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
        configured = True
    finally:
        if not configured:
            api.CloseHandle(handle)
    return handle


def _terminate(handle):
    _check(_kernel().TerminateJobObject(handle, 1))


def _close(handle):
    _check(_kernel().CloseHandle(handle))


class OwnedProcess:
    """A child and the Windows job which owns its descendants."""

    def __init__(self, process, handle, *, terminate_job=_terminate, close_handle=_close):
        self.process = process
        self._handle = handle
        self._terminate_job = terminate_job
        self._close_handle = close_handle
        self._lock = threading.RLock()

    @property
    def pid(self):
        return self.process.pid

    @property
    def stdout(self):
        return self.process.stdout

    @property
    def returncode(self):
        return self.process.returncode

    def terminate(self):
        with self._lock:
            if self._handle is None:
                raise ValueError("the process job is closed")
            self._terminate_job(self._handle)

    def poll(self):
        return self.process.poll()

    def wait(self, timeout=None):
        return self.process.wait(timeout=timeout)

    def cancel(self):
        with self._lock:
            if self._handle is None:
                return
            completed = False
            try:
                self.terminate()
                self.process.wait()
                completed = True
            finally:
                failure = None if completed else sys.exception()
                try:
                    self.close()
                except OSError as cleanup_error:
                    if failure is None:
                        raise
                    failure.add_note(f"job close also failed: {cleanup_error}")

    def kill(self):
        self.terminate()

    def close(self):
        with self._lock:
            if self._handle is not None:
                self._close_handle(self._handle)
                self._handle = None


def start(argv, **kwargs):
    """Start a command already assigned to its job."""
    api = _kernel()
    job = _job(api)
    started = False
    try:
        child = owned_winlaunch.start(job, argv, **kwargs)
        owner = OwnedProcess(child, job)
        started = True
        return owner
    finally:
        if not started:
            api.CloseHandle(job)
