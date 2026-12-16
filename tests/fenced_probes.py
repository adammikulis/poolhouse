"""Why a test that needs more than a fenced test run allows is left out of one (see ``pytest_collection_modifyitems`` in conftest.py).

``needs_commands`` and ``unsandboxed`` are markers; the probe of each runs once, and only when a collected test carries the marker.
"""
from __future__ import annotations

import contextlib
import subprocess
import sys
from functools import cache


@cache
def commands_of_grandchildren_unreadable() -> bool:
    """Whether this process may not read the command of a process that its child, under a sandbox of its own, started: a fenced test run reads
    the commands of its own sandbox's processes only, and the watch of a shard's processes samples what the run, in the sandbox it was given,
    started. Where that sandbox cannot be applied the commands are not read either."""
    if sys.platform != "darwin":
        return False
    import psutil

    from poolhouse.sandbox import seatbelt

    code =("import subprocess, sys, time; g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)', 'a-marker-word']); "
            "print(g.pid, flush=True); time.sleep(30)")
    child = subprocess.Popen([seatbelt.BINARY, "-p", "(version 1)(allow default)", sys.executable, "-c", code], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True)
    try:
        try:
            grandchild = int(child.stdout.readline())
        except ValueError:
            return True
        with contextlib.suppress(psutil.Error):
            return "a-marker-word" not in psutil.Process(grandchild).cmdline()
        return True
    finally:
        child.kill()
        child.wait()


@cache
def sandboxed_here() -> bool:
    """Whether this process runs in a sandbox, which a scheduled job's process refuses to do (`schedule.who`)."""
    from poolhouse.schedule import who

    return who.refused_here() == who.SANDBOXED


NEEDS_COMMANDS = ("a fenced test run may not read the commands of the processes its children start, which is what the watch of a shard's "
                  "processes samples; the unfenced macOS jobs run this")
UNSANDBOXED = ("a scheduled job's process refuses to run in a sandbox (`schedule.who`) and so does this one: a fenced test run is one, and has "
               "no process outside it to hold a job; the unfenced macOS jobs run these")


def left_out(markers) -> str:
    """The reason a test with these marker names is left out of this run, "" when it runs."""
    if "needs_commands" in markers and commands_of_grandchildren_unreadable():
        return NEEDS_COMMANDS
    if "unsandboxed" in markers and sandboxed_here():
        return UNSANDBOXED
    return ""
