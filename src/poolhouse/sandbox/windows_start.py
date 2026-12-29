"""Run a command inside a Windows box (`sandbox.windows`): as a restricted copy of this process's token at low integrity, in a job object of its own.

    python -I windows_start.py SPEC COMMAND [ARG...]

SPEC is JSON: the box's SID, the name of the event that ends it and the launcher's process id. The launcher runs this file and imports nothing of
it, so it holds nothing of the library. The command starts in this process's directory with this process's environment and standard streams, and this
process's exit status is the command's. Every process the command starts is in the job, and none outlives this process.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

FAILED = 125
"""The exit status of a command that could not be boxed: it was not run."""
LOW = "S-1-16-4096"
EVERYONE, USERS, RESTRICTED, ADMINISTRATORS = "S-1-1-0", "S-1-5-32-545", "S-1-5-12", "S-1-5-32-544"


def restricted(box: str):
    """A copy of this process's token at low integrity, with no privilege but the right to pass through a folder, no use of the administrators' group
    and restricting SIDs: the box's own, which tells its processes, and the account's, since Windows gives a named pipe to the account alone and a
    program could open none of its own without it. What keeps the box from writing is its integrity."""
    import win32api
    import win32con
    import win32security

    mine = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_ALL_ACCESS)
    sid = win32security.ConvertStringSidToSid
    user = win32security.GetTokenInformation(mine, win32security.TokenUser)[0]
    groups = win32security.GetTokenInformation(mine, win32security.TokenGroups)
    logon = [each for each, attributes in groups if attributes & 0xC0000000 == 0xC0000000]   # SE_GROUP_LOGON_ID: the window station and desktop
    restricting = [(each, 0) for each in (sid(box), sid(EVERYONE), sid(USERS), sid(RESTRICTED), *logon, user)]
    made = win32security.CreateRestrictedToken(mine, 0x1, [(sid(ADMINISTRATORS), 0)], [], restricting)   # DISABLE_MAX_PRIVILEGE
    win32security.SetTokenInformation(made, win32security.TokenIntegrityLevel, (sid(LOW), 0x20))   # SE_GROUP_INTEGRITY
    return made


def _job(ui: bool):
    """A job that ends its processes when it is closed and, with ``ui``, keeps them from the clipboard, the desktop, other programs' windows and the
    computer's settings."""
    import win32job

    job = win32job.CreateJobObject(None, "")
    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
    if ui:
        win32job.SetInformationJobObject(job, win32job.JobObjectBasicUIRestrictions, {"UIRestrictionsClass": 0xFF})
    return job


def assigned(process):
    """The job ``process`` is put in. Windows gives no window-system limits to a job nested in another's, so inside one the box has the rest."""
    import pywintypes
    import win32job

    for ui in (True, False):
        job = _job(ui)
        try:
            win32job.AssignProcessToJobObject(job, process)
        except pywintypes.error:
            if not ui:
                raise
            continue
        return job
    raise AssertionError("unreachable")


def _streams():
    """This process's standard handles, made inheritable, for the command."""
    import win32api
    import win32con
    import win32process

    started = win32process.STARTUPINFO()
    started.dwFlags = win32con.STARTF_USESTDHANDLES
    handles = [win32api.GetStdHandle(which) for which in (win32api.STD_INPUT_HANDLE, win32api.STD_OUTPUT_HANDLE, win32api.STD_ERROR_HANDLE)]
    for each in handles:
        win32api.SetHandleInformation(each, win32con.HANDLE_FLAG_INHERIT, win32con.HANDLE_FLAG_INHERIT)
    started.hStdInput, started.hStdOutput, started.hStdError = handles
    return started


def run(spec: dict, command: list[str]) -> int:
    """Start ``command`` boxed and wait for it, the launcher's word to stop or the launcher's end; then end every process of the box."""
    here = str(Path.cwd())
    os.chdir(Path(os.environ["SYSTEMROOT"]) / "System32")   # no library this process loads is looked for in the box's folder
    import win32api
    import win32con
    import win32event
    import win32job
    import win32process

    stop = win32event.OpenEvent(win32con.SYNCHRONIZE, False, spec["stop"])
    launcher = win32api.OpenProcess(win32con.SYNCHRONIZE, False, spec["launcher"])
    # CREATE_NO_WINDOW gives the command a console of its own: it is never attached to the person's, where it could type.
    process, thread, _, _ = win32process.CreateProcessAsUser(restricted(spec["sid"]), None, subprocess.list2cmdline(command), None, None, True,
                                                              win32con.CREATE_SUSPENDED | win32con.CREATE_NO_WINDOW, None, here, _streams())
    job = None
    try:
        job = assigned(process)
    finally:
        if job is None:   # a command no job holds is not run
            win32process.TerminateProcess(process, FAILED)
    win32process.ResumeThread(thread)
    first = win32event.WaitForMultipleObjects([process, stop, launcher], False, win32event.INFINITE)
    code = win32process.GetExitCodeProcess(process) if first == win32event.WAIT_OBJECT_0 else 1
    win32job.TerminateJobObject(job, 1)
    while win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]:
        time.sleep(0.01)
    return code


def launch(argv: list[str]) -> None:
    import pywintypes

    try:
        code = run(json.loads(argv[0]), argv[1:])
    except (OSError, ValueError, KeyError, TypeError, pywintypes.error) as why:   # the command was not run unboxed: say why and stop
        sys.stderr.write(f"poolhouse: the command could not be boxed: {why}\n")
        code = FAILED
    sys.stderr.flush()
    ctypes.windll.kernel32.ExitProcess(ctypes.c_uint(code & 0xFFFFFFFF))   # an NTSTATUS does not fit what `sys.exit` takes


if __name__ == "__main__":
    launch(sys.argv[1:])
