"""Create Windows processes with a job assigned at process creation."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import types
from ctypes import wintypes
from typing import ClassVar


class _StartupInfo(ctypes.Structure):
    _fields_: ClassVar = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                         ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                         ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                         ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                         ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                         ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _StartupInfoEx(ctypes.Structure):
    _fields_: ClassVar = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):
    _fields_: ClassVar = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                         ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


def _api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                     ctypes.POINTER(ctypes.c_size_t)]
    api.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    api.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                             ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    api.UpdateProcThreadAttribute.restype = wintypes.BOOL
    api.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    api.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                   wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                   ctypes.POINTER(_StartupInfoEx), ctypes.POINTER(_ProcessInfo)]
    api.CreateProcessW.restype = wintypes.BOOL
    return api


def _check(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def _environment(env):
    if env is None:
        return None
    entries = {}
    for key, value in env.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("environment can only contain strings")
        if "\0" in key or "\0" in value:
            raise ValueError("embedded null character")
        if not key or "=" in key[1:]:
            raise ValueError("illegal environment variable name")
        entries[key.upper()] = (key, value)
    text = "\0".join(f"{key}={value}" for key, value in sorted(entries.values(), key=lambda item: item[0].upper()))
    return ctypes.create_unicode_buffer(text + "\0\0")


def _create(job, *args):
    executable, command, _process_security, _thread_security, inherit, flags, env, cwd, startup = args
    if any(value is not None and "\0" in value for value in (executable, command, cwd)):
        raise ValueError("embedded null character")
    sys.audit("_winapi.CreateProcess", executable, command, cwd)
    api = _api()
    handles = (startup.lpAttributeList or {}).get("handle_list", [])
    size = ctypes.c_size_t()
    count = 1 + bool(handles)
    api.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
    if not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buf = ctypes.create_string_buffer(size.value)
    attributes = ctypes.cast(buf, ctypes.c_void_p)
    _check(api.InitializeProcThreadAttributeList(attributes, count, 0, ctypes.byref(size)))
    try:
        jobs = (wintypes.HANDLE * 1)(job)
        _check(api.UpdateProcThreadAttribute(attributes, 0, 0x2000d, jobs, ctypes.sizeof(jobs), None, None))
        if handles:
            inherited = (wintypes.HANDLE * len(handles))(*handles)
            _check(api.UpdateProcThreadAttribute(attributes, 0, 0x20002, inherited, ctypes.sizeof(inherited), None, None))
        info = _StartupInfoEx()
        info.StartupInfo.cb = ctypes.sizeof(info)
        info.StartupInfo.dwFlags = startup.dwFlags
        info.StartupInfo.wShowWindow = startup.wShowWindow
        info.StartupInfo.hStdInput = startup.hStdInput
        info.StartupInfo.hStdOutput = startup.hStdOutput
        info.StartupInfo.hStdError = startup.hStdError
        info.lpAttributeList = attributes
        cmd = ctypes.create_unicode_buffer(command) if command is not None else None
        environment = _environment(env)
        result = _ProcessInfo()
        _check(api.CreateProcessW(executable, cmd, None, None, inherit, flags | 0x80000 | 0x400,
                                  ctypes.cast(environment, ctypes.c_void_p) if environment is not None else None,
                                  cwd, ctypes.byref(info), ctypes.byref(result)))
        return result.hProcess, result.hThread, result.dwProcessId, result.dwThreadId
    finally:
        api.DeleteProcThreadAttributeList(attributes)


class _WinApi:
    def __init__(self, api, job):
        self._api = api
        self._job = job

    def __getattr__(self, name):
        return getattr(self._api, name)

    def CreateProcess(self, *args):
        return _create(self._job, *args)


class _Process(subprocess.Popen):
    def __init__(self, argv, *, job, **kwargs):
        self._job = job
        super().__init__(argv, **kwargs)

    def _execute_child(self, *args, **kwargs):
        import _winapi

        original = subprocess.Popen._execute_child
        context = dict(original.__globals__)
        context["_winapi"] = _WinApi(_winapi, self._job)
        execute = types.FunctionType(original.__code__, context, original.__name__, original.__defaults__, original.__closure__)
        return execute(self, *args, **kwargs)


def start(job, argv, **kwargs):
    """Start argv as a member of job using the standard subprocess options."""
    return _Process(argv, job=job, **kwargs)
