"""A parallel run that stops making progress ends by itself and names what was running."""

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import testrun
import testslots
import teststall
from teststall import NOTHING_RUNNING_S, RUNNING_S, STUCK_STATUS, StallWatch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def watch():
    now = [0.0]
    return now, StallWatch(clock=lambda: now[0])


def report(nodeid, when):
    return SimpleNamespace(nodeid=nodeid, when=when)


def test_collection_is_never_called_stuck():
    now, seen = watch()
    now[0] = 10 * RUNNING_S
    assert seen.stalled() == ""


def test_a_silent_running_test_is_named_after_the_longest_allowed_time():
    now, seen = watch()
    seen.pytest_runtest_logstart("tests/test_a.py::test_hangs")
    now[0] = RUNNING_S
    assert seen.stalled() == ""
    now[0] = RUNNING_S + 1
    assert "tests/test_a.py::test_hangs" in seen.stalled()


def test_a_controller_left_with_nothing_running_is_stuck_sooner():
    now, seen = watch()
    seen.pytest_runtest_logstart("tests/test_a.py::test_x")
    seen.pytest_runtest_logreport(report("tests/test_a.py::test_x", "???"))   # xdist's report of a crashed worker
    now[0] = NOTHING_RUNNING_S + 1
    assert "last finished: tests/test_a.py::test_x" in seen.stalled()


def test_a_stuck_run_ends_with_a_failing_status(capfd):
    now, seen = watch()
    seen.pytest_runtest_logstart("tests/test_a.py::test_hangs")
    now[0] = RUNNING_S + 1
    ended = []
    seen.watch(every=0, end=ended.append)
    assert ended == [STUCK_STATUS]
    assert "test_hangs" in capfd.readouterr().err


def test_only_the_controller_of_a_parallel_run_has_the_watch(monkeypatch):
    registered = []
    monkeypatch.setattr(StallWatch, "start", lambda self: None)
    monkeypatch.setenv(testslots.BEAT_ENV, "")
    plugins = SimpleNamespace(register=lambda plugin, name: registered.append(plugin))
    parallel = SimpleNamespace(numprocesses=2)
    teststall.pytest_configure(SimpleNamespace(option=parallel, pluginmanager=plugins))
    teststall.pytest_configure(SimpleNamespace(option=SimpleNamespace(numprocesses=0), pluginmanager=plugins))
    teststall.pytest_configure(SimpleNamespace(option=parallel, pluginmanager=plugins, workerinput={}))
    assert [type(plugin) for plugin in registered] == [StallWatch]


def test_the_runner_loads_the_watch_into_every_run():
    command = [sys.executable, "-m", "pytest", "-n", "2"]
    testrun.brokered(command, {})
    assert "teststall" in [command[at + 1] for at, word in enumerate(command[:-1]) if word == "-p"]


def test_a_beat_keeps_a_quiet_run_alive(tmp_path):
    beats = tmp_path / "beat"
    now = [0.0]
    seen = StallWatch(clock=lambda: now[0], waiting=beats)
    seen.pytest_runtest_logstart("tests/test_a.py::test_x")
    seen.pytest_runtest_logreport(report("tests/test_a.py::test_x", "teardown"))
    now[0] = 10 * RUNNING_S
    assert seen.stalled()
    beats.touch()
    assert seen.stalled() == ""


WAITING_TESTS = """import os, time
from pathlib import Path

import pytest

@pytest.mark.parametrize("number", range(4))
def test_work(number):
    time.sleep(3)
    with Path(os.environ["TEST_LOG"]).open("a") as log:
        log.write(f"{Path(os.environ['DEV_TEST_STALL_BEAT']).exists()}\\n")
"""


def test_a_wait_for_a_permit_at_the_broker_reaches_the_stall_watch_of_the_run(tmp_path):
    """Another run holds one of two permits, so one of this run's two workers waits, in the supervisor's admission server."""
    test_file = tmp_path / "test_waiting.py"
    test_file.write_text(WAITING_TESTS)
    log, held, done = tmp_path / "log", tmp_path / "held", tmp_path / "done"
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith(("DEV_TEST_", "PYTEST_"))}
    environment.update(DEV_TEST_SLOTS_DIR=str(tmp_path / "slots"), DEV_TEST_BUDGET="2", DEV_TEST_WAIT_S="60",
                       PYTHONPATH=str(SCRIPTS), TEST_LOG=str(log),
                       HOME=str(tmp_path), USERPROFILE=str(tmp_path), JOBS_HOME=str(tmp_path / "jobs"))
    broker = [sys.executable, str(SCRIPTS / "testslots.py")]
    hold = ("import pathlib, sys, time\npathlib.Path(sys.argv[1]).touch()\n"
            "end = time.time() + 80\nwhile time.time() < end and not pathlib.Path(sys.argv[2]).exists(): time.sleep(.1)")
    holder = subprocess.Popen([*broker, "run", "--want", "1", "--", sys.executable, "-c", hold, str(held), str(done)],
                              env=environment)
    try:
        deadline = time.monotonic() + 30
        while not held.exists():
            assert holder.poll() is None and time.monotonic() < deadline, "the other run was never granted its permit"
            time.sleep(.1)
        command = [*broker, "pytest", "--want", "2", "--", sys.executable, "-m", "pytest", "-q", "-n", "{workers}",
                   "-p", "testslots_pytest", "-p", "teststall", str(test_file)]
        result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=90)
    finally:
        done.touch()
        holder.wait(30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "True" in log.read_text().split(), log.read_text()
