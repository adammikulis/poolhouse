"""A sleeper subprocess for tests that need a live process."""

import subprocess
import sys


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])