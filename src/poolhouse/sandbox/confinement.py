"""Whether this process runs inside a confinement the engine made.

A process the operating system confines is never a person (docs/design-isolated-launcher.md, I17): what asks a question of a person, or
widens what a session may reach, refuses when this says yes, whatever the process's descriptors, terminal or environment say. The
answer comes from the operating system and not from anything the process holds, so the confined process cannot change it. Where the
check cannot be made the answer is yes: a refusal is the safe side.

macOS asks the kernel whether a sandbox applies to this process and refuses everything by default (``sandbox_check`` of the process and
of the operation ``default``, VERIFIED on 26.6). Linux looks for the marker file
the backend binds into the namespace read-only: the null device at a fixed path, which no unprivileged process can make (PREDICTED
until a Linux device runs the probe, P-wsl). Windows asks whether the token is restricted or an AppContainer's: every box of `sandbox.windows`
is restricted, and a restricted token makes no token that is not.
"""

from __future__ import annotations

import ctypes
import os
import stat
import sys
from pathlib import Path

__all__ = ["BOX_MARKER", "MARKER", "NESTED_ENV", "SYSTEM_SANDBOX_EXEC", "confined", "sandbox_exec", "seatbelt_state"]

MARKER = "/run/poolhouse/confined"
"""Where the Linux backend binds the null device, read-only, inside the namespace."""
BOX_MARKER = "com.poolhouse.box"
"""A system service no program offers, whose lookup an open box of the engine's (`sandbox.seatbelt_open`) refuses: how a process in one, which
allows by default, is told from a process under another program's deny-list."""
NAME_FILTER = 2
"""``SANDBOX_FILTER_GLOBAL_NAME``: the argument of `sandbox_check` that follows is a service's name."""
SYSTEM_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
NESTED_ENV = "POOLHOUSE_NESTED_SANDBOX"
"""Names the program a fenced test run puts in place of ``sandbox-exec`` (`isolation.test_nest`): its processes are in a sandbox already, inside
which the system's applies none."""
NULL_DEVICE = (1, 3)
"""The major and minor number of the null device, which the marker must be."""
TOKEN_QUERY = 0x8
TOKEN_IS_APP_CONTAINER = 29


def confined() -> bool:
    """Whether this process runs inside a confinement the engine made; yes when that cannot be told."""
    if sys.platform == "darwin":
        return _seatbelt()
    if sys.platform.startswith("linux"):
        return _marker()
    if os.name == "nt":
        return _windows()
    return True


def sandbox_exec() -> str:
    """The program that applies a Seatbelt profile for this process: the system's, except in a process of a fenced test run (a sandbox that
    allows by default), where it is the one `NESTED_ENV` names, a file this process cannot write. Anywhere else the variable says nothing."""
    named = os.environ.get(NESTED_ENV, "")
    if sys.platform != "darwin" or not named or not Path(named).is_file() or os.access(named, os.W_OK):
        return SYSTEM_SANDBOX_EXEC
    try:
        return named if seatbelt_state(os.getpid()) == "allows" else SYSTEM_SANDBOX_EXEC
    except (OSError, AttributeError):
        return SYSTEM_SANDBOX_EXEC


def seatbelt_state(pid: int) -> str:
    """What the kernel says of the sandbox of process ``pid``: ``none`` (no sandbox applies), ``refuses`` (a box of the engine's applies: its
    default is to refuse, as `(deny default ...)` profiles do, or it refuses the lookup of `BOX_MARKER`, as an open box does), ``allows`` (another
    sandbox whose default is to allow, a deny-list such as the one the test runner puts around the whole suite or a harness puts around its own
    tools) or ``unknown`` (the call failed). The one answer behind `confined` and behind the attestation of the launcher's proof
    (docs/design-isolated-launcher.md, 10.3): a process is confined, here and there, exactly when it is ``refuses``. Raises `OSError` or
    `AttributeError` where the library is missing."""
    library = ctypes.CDLL("/usr/lib/system/libsystem_sandbox.dylib")
    library.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    library.sandbox_check.restype = ctypes.c_int
    applies = library.sandbox_check(pid, None, 0)
    if applies == 0:
        return "none"
    if applies != 1:
        return "unknown"
    if library.sandbox_check(pid, b"default", 0) != 0:
        return "refuses"
    marked = library.sandbox_check(pid, b"mach-lookup", NAME_FILTER, ctypes.c_char_p(BOX_MARKER.encode()))
    return "refuses" if marked == 1 else "allows" if marked == 0 else "unknown"


def _seatbelt() -> bool:
    """A box of the engine's applies (`seatbelt_state`). A deny-list profile of another program, which holds no harness and is not the engine's
    confinement, is not one (a process in it is judged by what the node attests of its ancestry, not by this); a failed call counts as
    yes, the safe side."""
    try:
        return seatbelt_state(os.getpid()) in ("refuses", "unknown")
    except (OSError, AttributeError):
        return True


def _marker() -> bool:
    try:
        info = Path(MARKER).stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISCHR(info.st_mode) and (os.major(info.st_rdev), os.minor(info.st_rdev)) == NULL_DEVICE


def _windows() -> bool:
    from ctypes import wintypes

    kernel, advapi = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    # Without these types ctypes passes the process pseudo-handle (-1) as a 32-bit int, OpenProcessToken fails with an invalid handle, and
    # every Windows process was answered "confined" because the question could not be told.
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.IsTokenRestricted.argtypes = [wintypes.HANDLE]
    me = kernel.GetCurrentProcess()
    token, in_container, size, in_job = wintypes.HANDLE(), wintypes.DWORD(), wintypes.DWORD(), wintypes.BOOL()
    if not advapi.OpenProcessToken(me, TOKEN_QUERY, ctypes.byref(token)):
        return True
    try:
        if not advapi.GetTokenInformation(token, TOKEN_IS_APP_CONTAINER, ctypes.byref(in_container), ctypes.sizeof(in_container),
                                          ctypes.byref(size)):
            return True
        restricted = bool(advapi.IsTokenRestricted(token))
    finally:
        kernel.CloseHandle(token)
    if restricted:
        return True
    if not kernel.IsProcessInJob(me, None, ctypes.byref(in_job)):
        return True
    return bool(in_container.value)   # an AppContainer is a confinement with or without a job: a missing job must not read as unconfined
