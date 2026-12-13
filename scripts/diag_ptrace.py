"""Throwaway: which Seatbelt rule makes PT_ATTACH on a same-user bystander fail on a machine with developer mode on."""
import subprocess
import sys

CHILD = r'''
import ctypes, os, signal, sys, time
pid = int(sys.argv[1])
call = ctypes.CDLL(None, use_errno=True).ptrace
call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
got = call(10, pid, None, None)
err = ctypes.get_errno()
if got != -1:
    t = time.monotonic() + 3
    while time.monotonic() < t:
        try:
            os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
        except OSError:
            pass
        if call(11, pid, 1, None) != -1:
            break
        time.sleep(0.01)
    try:
        os.kill(pid, signal.SIGCONT)
    except OSError:
        pass
print("ATTACHED" if got != -1 else f"denied errno={err}")
'''
OPS = ["process-info*", "process-info-pidinfo", "process-info-setcontrol", "process-info-dirtycontrol", "process-info-rusage",
       "process-info-codesignature", "process-debug", "process*", "mach-priv-task-port", "mach-task-name", "signal", "process-exec*"]
CANDIDATES = [("baseline", "(version 1)(allow default)")]
for op in OPS:
    CANDIDATES.append((f"deny {op}", f"(version 1)(allow default)(deny {op})"))
    CANDIDATES.append((f"deny {op} others", f"(version 1)(allow default)(deny {op} (target others))"))
CANDIDATES.append(("deny syscall ptrace", "(version 1)(allow default)(deny syscall-unix (syscall-number 26))"))

bystander = subprocess.Popen(["/bin/sleep", "300"])
try:
    for name, profile in CANDIDATES:
        done = subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, sys.executable, "-I", "-c", CHILD, str(bystander.pid)],
                              capture_output=True, text=True, timeout=30, check=False)
        print(f"DIAG {name!r}: {done.stdout.strip() or done.stderr.strip()[:200]!r}", flush=True)
        subprocess.run(["kill", "-CONT", str(bystander.pid)], check=False)
finally:
    bystander.kill()
