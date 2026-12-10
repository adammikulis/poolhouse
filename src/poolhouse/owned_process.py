"""Launch and stop a process group owned by one run."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time

from poolhouse import darwin_group, owned_windows, platform

GRACE_S = 10  # The test runner's grace period for a process to stop after SIGTERM.


class Run:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self._closed = False
        self._lock = threading.RLock()

    @property
    def pid(self):
        return self.process.pid

    @property
    def stdout(self):
        return self.process.stdout

    @property
    def returncode(self):
        return self.poll()

    def poll(self) -> int | None:
        with self._lock:
            if self._closed:
                return self.process.returncode
            result = (darwin_group.wait_child(self.process.pid) if sys.platform == 'darwin' else
                      os.waitid(os.P_PID, self.process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT))
            if result is None:
                return None
            return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status

    def _signal(self, number: int) -> None:
        try:
            os.killpg(self.process.pid, number)
        except ProcessLookupError:
            pass
        except PermissionError:
            if sys.platform != 'darwin' or not darwin_group.quiescent(self.process):
                raise

    def wait(self) -> int:
        while self.poll() is None:
            time.sleep(.02)
        self.close()
        return self.process.returncode

    def cancel(self) -> None:
        with self._lock:
            if self._closed:
                return
            if self.poll() is None:
                self._signal(signal.SIGTERM)
                deadline = time.monotonic() + GRACE_S
                while self.poll() is None and time.monotonic() < deadline:
                    time.sleep(.02)
            self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self.poll()
                self._signal(signal.SIGKILL)
            finally:
                # The leader is reaped on every path, also when the group could not be signalled or verified, so that none is left a zombie.
                self.process.wait()
                self._closed = True


def start(argv, **kwargs) -> Run | owned_windows.OwnedProcess:
    """Start a process in a group owned by this handle."""
    if platform.is_windows():
        return owned_windows.start(argv, **kwargs)
    return Run(platform.start_process(argv, **kwargs))
