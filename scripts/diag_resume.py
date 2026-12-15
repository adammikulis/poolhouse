"""Throwaway: what state a process is in after a PT_ATTACH, PT_DETACH and SIGCONT on the macOS runner, and whether it goes on."""
import ctypes
import os
import signal
import subprocess
import sys
import time

ATTACHER = r'''
import ctypes, os, signal, subprocess, sys, time
mode = sys.argv[2]
if sys.argv[1] == "spawn":
    target = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    pid = target.pid
    time.sleep(1)
else:
    pid = int(sys.argv[1])
libc = ctypes.CDLL(None, use_errno=True)
call = libc.ptrace
call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
def state():
    return subprocess.run(["ps", "-o", "stat=,wchan=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
t0 = time.monotonic()
def say(what):
    print(f"  [{time.monotonic() - t0:6.3f}] {what} state={state()!r}", flush=True)
got = call(10, pid, None, None)
say(f"attach -> {got} errno={ctypes.get_errno()}")
if got == -1:
    sys.exit(0)
detached = False
for i in range(500):
    try:
        w = os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
    except OSError as e:
        w = ("oserror", e.errno)
    r = call(11, pid, 1, None)
    if i < 5 or r != -1:
        say(f"try {i}: waitpid={w} detach={r} errno={ctypes.get_errno()}")
    if r != -1:
        detached = True
        break
    time.sleep(0.01)
say(f"detached={detached}")
if mode == "cont":
    os.kill(pid, signal.SIGCONT)
    say("after SIGCONT")
elif mode == "contloop":
    for _ in range(5):
        os.kill(pid, signal.SIGCONT)
        time.sleep(0.2)
    say("after 5 SIGCONT")
elif mode == "detachzero":
    r = call(11, pid, 1, None)
    say(f"second detach {r}")
    os.kill(pid, signal.SIGCONT)
    say("after SIGCONT")
time.sleep(1)
say("a second later")
if sys.argv[1] == "spawn":
    target.stdin.close()
    try:
        print("  ENDED code", target.wait(timeout=10), flush=True)
    except subprocess.TimeoutExpired:
        print("  STUCK after stdin closed", state(), flush=True)
        target.kill()
'''


def state(pid):
    return subprocess.run(["ps", "-o", "stat=,wchan=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def run(mode, who):
    print(f"DIAG mode={mode} attacher={who}", flush=True)
    target = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    time.sleep(1)
    print(f"  before: state={state(target.pid)!r}", flush=True)
    if who == "child":
        done = subprocess.run([sys.executable, "-I", "-c", ATTACHER, str(target.pid), mode], capture_output=True, text=True, timeout=60)
        print(done.stdout, done.stderr[:300], flush=True)
    else:
        pass
    print(f"  after: state={state(target.pid)!r}", flush=True)
    target.stdin.close()
    try:
        code = target.wait(timeout=10)
        print(f"  ENDED code={code}", flush=True)
    except subprocess.TimeoutExpired:
        print(f"  STUCK after stdin closed: state={state(target.pid)!r}", flush=True)
        os.kill(target.pid, signal.SIGCONT)
        time.sleep(1)
        print(f"  after one more SIGCONT: state={state(target.pid)!r} alive={target.poll() is None}", flush=True)
        target.kill()
        target.wait()


for mode in ("cont", "contloop", "detachzero", "none"):
    run(mode, "child")
for mode in ("cont", "contloop"):
    print(f"DIAG parent-of-target mode={mode}", flush=True)
    done = subprocess.run([sys.executable, "-I", "-c", ATTACHER, "spawn", mode], capture_output=True, text=True, timeout=90)
    print(done.stdout, done.stderr[:300], flush=True)
