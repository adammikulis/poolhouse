"""Windows job objects for owned process trees."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import ClassVar

if __name__ != "__main__":
    from poolhouse import platform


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
    api.GetCurrentProcess.restype = wintypes.HANDLE
    api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    api.AssignProcessToJobObject.restype = wintypes.BOOL
    api.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                    ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.DuplicateHandle.restype = wintypes.BOOL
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


def _inheritable(api, handle):
    duplicate = wintypes.HANDLE()
    process = api.GetCurrentProcess()
    _check(api.DuplicateHandle(process, handle, process, ctypes.byref(duplicate), 0, True, 2))
    return duplicate.value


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
        if self._handle is None:
            raise ValueError("the process job is closed")
        self._terminate_job(self._handle)

    def poll(self):
        return self.process.poll()

    def wait(self, timeout=None):
        return self.process.wait(timeout=timeout)

    def cancel(self):
        if self._handle is None:
            return
        try:
            self.terminate()
            self.process.wait()
        finally:
            self.close()

    def kill(self):
        self.terminate()

    def close(self):
        if self._handle is not None:
            handle, self._handle = self._handle, None
            self._close_handle(handle)


def start(argv, **kwargs):
    """Start a command in a job, returning its process and owned job handle."""
    import msvcrt

    api = _kernel()
    job = _job(api)
    inherited_job = None
    read_fd = write_fd = None
    child = None
    started = False
    try:
        inherited_job = _inheritable(api, job)
        read_fd, write_fd = os.pipe()
        pipe_handle = msvcrt.get_osfhandle(write_fd)
        os.set_handle_inheritable(pipe_handle, True)
        startup = kwargs.pop("startupinfo", None) or subprocess.STARTUPINFO()
        attrs = dict(startup.lpAttributeList or {})
        attrs["handle_list"] = [*attrs.get("handle_list", []), inherited_job, pipe_handle]
        startup.lpAttributeList = attrs
        kwargs["close_fds"] = True
        kwargs["startupinfo"] = startup
        interpreter = getattr(sys, "_base_executable", None) or sys.executable
        child = platform.start_grouped([interpreter, "-I", str(Path(__file__).resolve()), "--bootstrap",
                                        str(inherited_job), str(pipe_handle), *argv], **kwargs)
        api.CloseHandle(inherited_job)
        inherited_job = None
        os.close(write_fd)
        write_fd = None
        if os.read(read_fd, 1) != b"1":
            child.wait()
            raise OSError("the child could not join its process job")
        owner = OwnedProcess(child, job)
        started = True
        return owner
    finally:
        if not started:
            if child is not None and child.poll() is None:
                child.kill()
            api.CloseHandle(job)
            if child is not None:
                child.wait()
        if inherited_job is not None:
            api.CloseHandle(inherited_job)
        if read_fd is not None:
            os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)


def _bootstrap(handle, pipe, argv):
    import msvcrt

    api = _kernel()
    fd = msvcrt.open_osfhandle(pipe, os.O_WRONLY)
    try:
        _check(api.AssignProcessToJobObject(handle, api.GetCurrentProcess()))
        _check(api.CloseHandle(handle))
        os.write(fd, b"1")
    finally:
        os.close(fd)
    return subprocess.call(argv)


if __name__ == "__main__" and sys.argv[1:2] == ["--bootstrap"]:
    raise SystemExit(_bootstrap(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]))
