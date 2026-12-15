"""Throwaway: which way of letting a traced process go leaves none of them stopped or stuck, spawned as the test spawns it?"""
import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import time

sys.path.insert(0, "src/poolhouse/isolation")
import probe  # noqa: E402

CHILD = "import sys; sys.stdin.read()"
call = probe.libc().ptrace
call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]


def state(pid):
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def v1(pid):
    return probe.ptrace(pid)


def v2(pid):
    """The probe's attach and detach, then SIGCONT again until the process is seen running, for up to half a second."""
    attached = call(10, pid, None, None)
    if attached == -1:
        return -1
    later = time.monotonic() + 5
    while time.monotonic() < later:
        with contextlib.suppress(OSError):
            os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
        if call(11, pid, 1, None) != -1:
            break
        time.sleep(0.01)
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGCONT)
        time.sleep(0.01)
    return attached


def v3(pid):
    """Wait until the process is stopped (it is listed T), then detach, then SIGCONT until it is not listed T."""
    attached = call(10, pid, None, None)
    if attached == -1:
        return -1
    end = time.monotonic() + 5
    while time.monotonic() < end and "T" not in state(pid):
        time.sleep(0.01)
    while time.monotonic() < end:
        with contextlib.suppress(OSError):
            os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
        if call(11, pid, 1, None) != -1:
            break
        time.sleep(0.01)
    end = time.monotonic() + 3
    while time.monotonic() < end:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGCONT)
        if "T" not in state(pid):
            break
        time.sleep(0.01)
    return attached


for name, way in (("v1 probe.ptrace", v1), ("v2 repeated SIGCONT", v2), ("v3 wait for the stop, SIGCONT until running", v3)):
    for session in (True, False):
        for pause in (0.0, 0.05):
            results = []
            for _ in range(20):
                target = subprocess.Popen([sys.executable, "-I", "-c", CHILD], stdin=subprocess.PIPE, start_new_session=session)
                time.sleep(pause)
                way(target.pid)
                after = state(target.pid)
                target.stdin.close()
                try:
                    target.wait(timeout=6)
                    results.append("ok")
                except subprocess.TimeoutExpired:
                    results.append(f"STUCK(after={after},later={state(target.pid)})")
                    target.kill()
                    target.wait()
            stuck = [each for each in results if each != "ok"]
            print(f"DIAG {name} session={session} pause={pause}: {20 - len(stuck)}/20 ok {stuck[:3]}", flush=True)
