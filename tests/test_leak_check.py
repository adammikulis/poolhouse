"""A test run fails when it leaves a process running, and stops it: every process a test starts has an owner and ends with it. It signals
no process outside itself."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import testslots_runner
from machine_guard import MARK

from poolhouse import owned_process, procscan, strays
from poolhouse.lock import pid_alive

TESTS = Path(__file__).resolve().parent
SRC = TESTS.parent / "src"
CONFTEST = "from environ_guard import nodes_stop_with_this_process  # noqa: F401\n"
LEAKING = """
import subprocess, sys, os
def test_starts_a_process_and_forgets_it():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    open(os.environ["LEAKED_PID_FILE"], "w").write(str(child.pid))
"""
CLEAN = """
import subprocess, sys
def test_starts_a_process_and_ends_it():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    child.kill()
    child.wait()
"""
TRACKED = """
import multiprocessing
def test_uses_what_makes_the_interpreter_start_a_helper_of_its_own():
    multiprocessing.get_context("spawn").Event()
"""
KEPT = """
import sys
from poolhouse.sandbox import denial_log
def test_starts_the_stream_this_process_keeps_to_its_end(monkeypatch):
    # PLUMBING: a sleeper stands in for `log stream`, which no run inside a sandbox may start
    monkeypatch.setattr(denial_log, "stream_command", lambda: [sys.executable, "-c", "import time; time.sleep(300)"])
    denial_log.shared()._launch()
    assert denial_log.shared().running()
"""
#: starts a process that carries a leaked supervisor's command line and exits, so that nothing is above what it started
DETACH = ("import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)', *sys.argv[1:]], "
          "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)")


def inner_run(tmp_path: Path, source: str) -> tuple[subprocess.CompletedProcess, int]:
    """A pytest run of its own over one test, with the guard these tests all have, and the pid of the process the test left (0 for none)."""
    (tmp_path / "conftest.py").write_text(CONFTEST)
    (tmp_path / "test_inner.py").write_text(source)
    mark = tmp_path / "leaked.pid"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), str(TESTS)]), "LEAKED_PID_FILE": str(mark)}
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "0", "--rootdir", str(tmp_path), str(tmp_path)],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False)
    return run, int(mark.read_text()) if mark.exists() else 0


def test_a_run_that_leaves_a_process_running_fails_and_the_process_is_stopped(tmp_path):
    run, leaked = inner_run(tmp_path, LEAKING)
    assert run.returncode != 0, run.stdout
    assert "this test run left processes running" in run.stdout and str(leaked) in run.stdout
    assert "[started in test_inner.py::test_starts_a_process_and_forgets_it (call)]" in run.stdout   # it says which test to fix
    deadline = time.monotonic() + 15
    while pid_alive(leaked) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pid_alive(leaked)


def test_a_run_whose_tests_end_what_they_start_passes(tmp_path):
    run, _leaked = inner_run(tmp_path, CLEAN)
    assert run.returncode == 0, run.stdout


def test_the_helper_the_interpreter_starts_for_itself_is_not_a_process_a_test_left(tmp_path):
    run, _leaked = inner_run(tmp_path, TRACKED)
    assert run.returncode == 0, run.stdout


def test_the_one_log_stream_a_process_keeps_for_its_sandbox_is_not_a_process_a_test_left(tmp_path):
    run, _leaked = inner_run(tmp_path, KEPT)
    assert run.returncode == 0, run.stdout


@pytest.mark.parametrize("whose", ["another session's", "another worker's of this run"])
def test_code_that_stops_strays_signals_no_process_this_one_did_not_start(tmp_path, whose):
    state = tmp_path / "node"
    state.mkdir()
    owner = subprocess.Popen([sys.executable, "-c", "pass"])
    owner.wait()
    words = ["-m", "poolhouse.node_launch", "supervise", "--state", str(state), "--parent-pid", str(owner.pid)]
    environment = {name: value for name, value in os.environ.items() if name != MARK or whose != "another session's"}
    started = subprocess.run([sys.executable, "-c", DETACH, *words], env=environment, capture_output=True, text=True, check=True)
    outside = int(started.stdout)
    try:
        listed = [row for row in strays.rows() if row[0] == outside]
        [stray] = strays.scan(procs=listed)
        assert stray.safe, stray.why   # a leftover that `runtime ensure` ends on the owner's computer
        assert strays.stop([stray], grace_s=5) == [] and pid_alive(outside)
    finally:
        for row in strays.rows():
            if row[0] == outside and row[3][-len(words):] == tuple(words):
                os.kill(outside, 9)


@pytest.mark.skipif(os.name != "posix", reason="a process group is a POSIX thing; Windows runs hold their processes in a job")
def test_the_runner_fails_a_run_that_ended_well_and_left_a_process_in_its_group(capsys):
    sleeps = [sys.executable, "-c", "import time; time.sleep(300)"]   # macOS shows no environment of a system program such as `sleep`
    run = owned_process.start(["/bin/sh", "-c", '"$@" & exit 0', "sh", *sleeps], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 15
    while not procscan.in_group(run.pid) and run.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        assert testslots_runner.ended(run) == testslots_runner.LEFT_BEHIND_STATUS
        assert "test_the_runner_fails_a_run_that_ended_well_and_left_a_process_in_its_group (call)]" in capsys.readouterr().out
    finally:
        run.cancel()
    assert procscan.in_group(run.pid) == []


def test_the_runner_keeps_the_status_of_a_run_that_left_nothing():
    run = owned_process.start([sys.executable, "-c", "raise SystemExit(3)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    assert testslots_runner.ended(run) == 3
