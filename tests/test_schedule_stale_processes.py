"""The daily check `no-stale-processes` names a process that outlived its owner and says how to end it (`poolhouse.schedule.stale_processes`)."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from poolhouse import daily_checks, strays
from poolhouse.schedule import checks, stale_processes


def decoy(state, owner: int) -> subprocess.Popen:
    """A real process with the command line of a node supervisor owned by process ``owner``."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "-m", "poolhouse.node_launch", "supervise", "--state", str(state),
                             "--parent-pid", str(owner)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


@pytest.fixture
def leaked(tmp_path):
    state = tmp_path / "node"
    state.mkdir()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    child = decoy(state, gone.pid)
    deadline = time.monotonic() + 20
    while not [row for row in strays.rows() if row[0] == child.pid] and time.monotonic() < deadline:
        time.sleep(0.05)
    yield child
    child.kill()
    child.wait()


def own(child: subprocess.Popen):
    return lambda: [row for row in strays.rows() if row[0] == child.pid]


def test_the_check_is_one_of_the_core_flows_and_is_run_by_the_core_job():
    assert "no-stale-processes" in checks.names()
    assert "no-stale-processes" in daily_checks.names_in("core")


def test_a_leaked_supervisor_fails_the_check_with_its_pid_and_how_to_end_it(leaked):
    state, why = stale_processes.check(scan=lambda: strays.scan(procs=own(leaked)()), listed=own(leaked))
    assert state == "failed"
    assert f"pid {leaked.pid}" in why and f"kill {leaked.pid}" in why and "has exited" in why


def test_nothing_stray_passes_and_a_computer_that_lists_no_process_is_skipped():
    assert stale_processes.check(scan=lambda: [], listed=lambda: [(1, 0, 0.0, ("init",))]) == (
        "ok", "no process outlives its owner or runs from an older runtime")
    assert stale_processes.check(scan=lambda: [], listed=lambda: [])[0] == "skipped"


def test_a_long_list_of_strays_is_cut_to_the_first_few_and_counted():
    many = [strays.Stray(pid, "test node", "its owner has exited", f"kill {pid}") for pid in range(100, 100 + stale_processes.SHOWN + 3)]
    state, why = stale_processes.check(scan=lambda: many, listed=lambda: [(1, 0, 0.0, ("init",))])
    assert state == "failed" and "and 3 more" in why and why.startswith(f"{len(many)} stray process(es)")
