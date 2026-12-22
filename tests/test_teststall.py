"""A parallel run that stops making progress ends by itself and names what was running."""

import sys
from types import SimpleNamespace

import testrun
import testslots
import teststall
from teststall import NOTHING_RUNNING_S, RUNNING_S, STUCK_STATUS, StallWatch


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


def test_a_run_waiting_for_permits_is_not_stuck(tmp_path, monkeypatch):
    beats = tmp_path / "beat"
    now = [0.0]
    seen = StallWatch(clock=lambda: now[0], waiting=beats)
    seen.pytest_runtest_logstart("tests/test_a.py::test_x")
    seen.pytest_runtest_logreport(report("tests/test_a.py::test_x", "teardown"))
    now[0] = 10 * RUNNING_S
    assert seen.stalled()
    monkeypatch.setenv(testslots.BEAT_ENV, str(beats))
    testslots.beat()
    assert seen.stalled() == ""
