import os, subprocess, sys, time
import psutil
p = subprocess.Popen(["llama-server", "-c", "import time; time.sleep(8)"], executable=sys.executable)
time.sleep(1.5)
q = psutil.Process(p.pid)
print("DIAGNAME", sys.executable, os.path.realpath(sys.executable), q.cmdline(), q.name(), flush=True)
p.kill()
