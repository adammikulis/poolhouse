"""What PT_ATTACH to a parent does on this computer, and which way of letting it go works. Usage: ptrace_diag.py parent LOG | child PPID LOG"""

import ctypes
import os
import signal
import subprocess
import sys
import time

libc = ctypes.CDLL(None, use_errno=True)
call = libc.ptrace
call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
mode, log = sys.argv[1], sys.argv[-1]


def say(text):
    with open(log, "a") as out:
        out.write(f"{time.monotonic():.2f} {text}\n")


if mode == "idle":
    sys.stdin.readline()
elif mode == "parent":
    child = subprocess.Popen([sys.executable, __file__, "child", str(os.getpid()), log], stdout=subprocess.PIPE)
    child.stdout.readline()
    say("parent resumed")
else:
    ppid = int(sys.argv[2])
    attached = call(10, ppid, None, None)
    say(f"attach -> {attached} errno={ctypes.get_errno()}")
    if attached != -1:
        time.sleep(1)
        for name, step in (
            ("waitpid", lambda: os.waitpid(ppid, os.WNOHANG | os.WUNTRACED)),
            ("detach addr=1", lambda: call(11, ppid, 1, None)),
            ("detach addr=0", lambda: call(11, ppid, 0, None)),
            ("continue addr=1", lambda: call(7, ppid, 1, None)),
            ("detach addr=1 again", lambda: call(11, ppid, 1, None)),
            ("sigcont", lambda: os.kill(ppid, signal.SIGCONT)),
            ("waitpid blocking", lambda: os.waitpid(ppid, os.WUNTRACED)),
            ("detach addr=1 last", lambda: call(11, ppid, 1, None)),
        ):
            try:
                say(f"{name} -> {step()} errno={ctypes.get_errno()}")
            except OSError as error:
                say(f"{name} raised {error}")
            time.sleep(1)
    print("done", flush=True)
    say("child done")
