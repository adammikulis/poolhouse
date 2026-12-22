"""Ends a parallel run whose controller has stopped making progress, naming what was running.

A hung test is ended by pytest-timeout in its worker. When workers die that way, the xdist controller itself can stop: no test runs
and the session never ends. This watch, in the controller, ends that too.
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import testslots

NOTHING_RUNNING_S = 300.0
"""Silence after which a run with no test running is stuck."""
RUNNING_S = 2700.0
"""Silence after which a running test is stuck: above the longest `@pytest.mark.timeout` of this project."""
STUCK_STATUS = 4


class StallWatch:
    def __init__(self, clock=time.monotonic, waiting: Path | None = None):
        self.clock = clock
        self.waiting = waiting
        self.running: set[str] = set()
        self.last = ""
        self.seen: float | None = None

    @pytest.hookimpl
    def pytest_runtest_logstart(self, nodeid):
        self.running.add(nodeid)
        self.seen = self.clock()

    @pytest.hookimpl
    def pytest_runtest_logreport(self, report):
        if report.when not in ("setup", "call"):   # a teardown, or the report xdist makes of a crashed worker's test
            self.running.discard(report.nodeid)
            self.last = report.nodeid
        self.seen = self.clock()

    def stalled(self) -> str:
        """Why the run is stuck, else empty. Before the first test it is collection, which the runner bounds."""
        if self.seen is None:
            return ""
        quiet = self.clock() - self.seen
        if self.waiting is not None:
            with contextlib.suppress(OSError):   # no file: nothing has waited for permits
                quiet = min(quiet, time.time() - self.waiting.stat().st_mtime)
        if quiet <= (RUNNING_S if self.running else NOTHING_RUNNING_S):
            return ""
        named = ", ".join(sorted(self.running)) or f"none (last finished: {self.last or 'none'})"
        return f"test: no progress for {quiet:.0f} s; the run is stuck and ends now. Running: {named}"

    def watch(self, every: float = 5.0, end=os._exit) -> None:
        while not (why := self.stalled()):
            time.sleep(every)
        sys.__stderr__.write(why + "\n")
        sys.__stderr__.flush()
        end(STUCK_STATUS)

    def start(self) -> None:
        threading.Thread(target=self.watch, daemon=True, name="stall-watch").start()


def pytest_configure(config):
    """The watch runs in the controller of a parallel run and nowhere else."""
    if getattr(config.option, "numprocesses", None) and not hasattr(config, "workerinput"):
        beats = Path(tempfile.gettempdir()) / f"teststall-{os.getpid()}.beat"
        os.environ[testslots.BEAT_ENV] = str(beats)   # the workers, started after this, touch it while they wait for permits
        watch = StallWatch(waiting=beats)
        config.pluginmanager.register(watch, "stall-watch")
        watch.start()
