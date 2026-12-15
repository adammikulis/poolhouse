"""Throwaway: does a process that was traced and let go end when its stdin closes, spawned as the test spawns it (own session, no wait)?"""
import subprocess
import sys
import time

sys.path.insert(0, "src/poolhouse/isolation")
import probe  # noqa: E402

CHILD = "import sys; sys.stdin.read()"


def state(pid):
    return subprocess.run(["ps", "-o", "stat=,wchan=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


for session in (True, False):
    for pause in (0.0, 0.05, 1.0):
        results = []
        for _ in range(8):
            target = subprocess.Popen([sys.executable, "-I", "-c", CHILD], stdin=subprocess.PIPE, start_new_session=session)
            time.sleep(pause)
            before = state(target.pid)
            got = probe.ptrace(target.pid)
            after = state(target.pid)
            target.stdin.close()
            try:
                code = target.wait(timeout=8)
                results.append(("ended", code))
            except subprocess.TimeoutExpired:
                results.append(("STUCK", before, got, after, state(target.pid)))
                target.kill()
                target.wait()
        print(f"DIAG session={session} pause={pause}: {results}", flush=True)
