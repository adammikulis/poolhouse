"""Processor cores for test admission: what each permit's process tree uses, what each kind of work was measured to use, and
what the computer's other programs use.

A permit counts for what it is expected to use until it has settled, then for what it is measured to use, so a test that starts
a compiler or a browser holds back new admissions and one that only waits does not. Running work is never stopped for it."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import testmemory

from poolhouse import files

try:
    import psutil
except ImportError:  # an interpreter with no psutil (a bare build runner): each permit counts as one core
    psutil = None

HISTORY = "cores.json"
"""The measured peaks per kind of work, in thousandths of a core per worker (`testmemory.learn`)."""
HOST = "host.json"
EXPECTED = 1.0
"""Cores per worker of work never measured, and the least any permit is admitted at."""
IDLE = 0.25
"""Cores a settled permit counts for when it uses less."""
SETTLED_S = 10.0
"""Seconds after its grant from which a permit counts for what it is measured to use, not for what was expected."""
SETTLED_ENV = "DEV_TEST_SETTLED_S"
STALE_S = 5.0
"""Seconds after which the record of the other programs' cores says nothing."""
OTHER_ENV = "DEV_TEST_OTHER_CORES"
CHILDREN_COUNTED = sys.platform.startswith("linux")
"""Whether a process's figure holds the time of the children it has reaped; macOS and Windows report none."""


def expected(history: dict[str, list[int]], key: str) -> float:
    """Cores one worker of this work is admitted at: the mean of its recent measured peaks, never under one. The mean, not the
    greatest, so one test that compiles does not hold back every test of its file; the measurement covers it while it runs."""
    values = history.get(key)
    return max(EXPECTED, sum(values) / len(values) / 1000) if values else EXPECTED


def settled_s() -> float:
    named = os.environ.get(SETTLED_ENV, "")
    return float(named) if named.replace(".", "", 1).isdigit() else SETTLED_S


def charge(data: dict, now: float) -> float:
    """The cores a granted record counts for."""
    workers = data.get("granted", 0)
    admitted = data.get("cores_unit", EXPECTED) * workers
    cores = data.get("cores")
    if cores is None or now - float(data.get("granted_at") or now) < settled_s():
        return max(cores or 0.0, admitted)
    return max(cores, IDLE * workers)


def seconds(process) -> float:
    """The processor seconds a process has used, with those of its reaped children where the system says."""
    times = process.cpu_times()
    own = times.user + times.system
    return own + (times.children_user + times.children_system if CHILDREN_COUNTED else 0.0)


def used(before: tuple[float, dict], now: float, times: dict[tuple[int, float], float]) -> float:
    """The cores a tree used between the reading ``before`` (wall time, seconds per ``(pid, start)``) and ``times`` at ``now``.
    A process that began after the reading counts whole; one older than that and unseen then has no figure to start from."""
    then, earlier = before
    spent = sum(max(0.0, value - earlier[key]) if key in earlier else value if key[1] >= then - 0.1 else 0.0
                for key, value in times.items())
    if CHILDREN_COUNTED:    # a child reaped since is in its parent's figure now, with the time already counted before
        spent -= sum(value for key, value in earlier.items() if key not in times)
    return max(0.0, spent) / max(0.001, now - then)


def _busy() -> float:
    """The processor seconds the whole computer has spent working."""
    times = psutil.cpu_times()
    return sum(times) - times.idle - getattr(times, "iowait", 0.0)


def _host(directory: Path) -> dict:
    try:
        with files.reading(directory / HOST) as handle:
            found = json.load(handle)
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def sample_host(directory: Path, tests: float) -> None:
    """Record what the other programs use: the processors busy since the last record, less the ``tests`` trees' cores.
    The caller holds the directory mutex."""
    if psutil is None:
        return
    now, busy, last = time.time(), _busy(), _host(directory)
    since = now - last.get("at", 0.0)
    if since < 0.5:
        return
    other = 0.0
    if since <= STALE_S:
        other = (last.get("other", 0.0) + max(0.0, (busy - last["busy"]) / since - tests)) / 2    # damped: a spike counts half
    temporary = directory / f".{HOST}.{os.getpid()}.tmp"
    temporary.write_text(json.dumps({"at": now, "busy": busy, "other": other}))
    files.promote(temporary, directory / HOST)


def other(directory: Path, machine_wide: bool) -> float:
    """The cores the other programs use: ``DEV_TEST_OTHER_CORES`` when set, else the last record of the machine-wide
    directory; a directory of its own (a test of the broker) takes no account of them."""
    named = os.environ.get(OTHER_ENV, "")
    if named.replace(".", "", 1).isdigit():
        return float(named)
    last = _host(directory) if machine_wide else {}
    return last.get("other", 0.0) if time.time() - last.get("at", 0.0) <= STALE_S else 0.0


def taken(others: float, cap: int, reserved: int) -> float:
    """The cores of the budget the other programs take: what they use over the reserved ones, leaving tests a quarter."""
    return min(max(0.0, others - reserved), float(cap - max(1, cap // 4)))


def load(directory: Path) -> dict[str, list[int]]:
    return testmemory.load(directory, HISTORY)


def learn(directory: Path, key: str, cores: float) -> None:
    """Add one measured peak per worker; the caller holds the directory mutex."""
    testmemory.learn(directory, key, round(cores * 1000), HISTORY)


def shown(cores: dict, budget: int) -> str:
    """What `testslots.status` says about cores, as one line."""
    return (f"cores: the tests' processes use {cores['tests']:.1f} of {budget}, counted at {cores['counted']:.1f}; "
            f"other programs take {cores['taken']:.1f} of the budget")


def report(status: dict) -> str:
    """The cores line and one line for each running run."""
    return "\n".join([shown(status["cores"], status["budget"]),
                      *(f"  run pid {run['pid']} owner {run.get('owner') or 'unknown'}: {run['cores']:.1f} cores; {run['label']}"
                        for run in status["runs"] if run["state"] == "running")])
