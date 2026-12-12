"""Logs every os.kill and os.killpg this process makes, with who called, to /tmp/spy.log."""

import os
import time
import traceback

_kill, _killpg = os.kill, os.killpg


def _say(kind, pid, number):
    stack = "".join(traceback.format_stack(limit=6)[:-1]).replace("\n", " | ")
    with open("/tmp/spy.log", "a") as out:
        out.write(f"{time.strftime('%H:%M:%S')} {kind}({pid}, {number}) me={os.getpid()} {stack}\n")


def kill(pid, number):
    if number not in (0,):
        _say("kill", pid, number)
    return _kill(pid, number)


def killpg(pid, number):
    _say("killpg", pid, number)
    return _killpg(pid, number)


os.kill, os.killpg = kill, killpg
