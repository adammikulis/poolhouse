"""Test daemons are stopped by their owning fixture."""

import subprocess
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace

import daemon_guard
import psutil
import pytest

from poolhouse import jobs, node_launch, procscan


def test_a_released_supervisor_is_waited_for_before_reporting_a_leak(monkeypatch, tmp_path):
    replies = iter([None, 0])
    owner = SimpleNamespace(pid=42, poll=lambda: next(replies, 0))
    child = daemon_guard.Started('supervisor', owner)
    child.state = tmp_path / 'node'

    @contextmanager
    def watching():
        yield [child]

    monkeypatch.setattr(daemon_guard, 'watching', watching)
    monkeypatch.setattr(node_launch, 'supervised', lambda state: False)
    fixture = daemon_guard.daemons_stop_with_the_test.__wrapped__()
    next(fixture)
    with pytest.raises(StopIteration):
        next(fixture)


def test_a_running_supervisor_is_reported_when_it_still_holds_its_lock(monkeypatch, tmp_path):
    owner = SimpleNamespace(pid=42, poll=lambda: None)
    child = daemon_guard.Started('supervisor', owner)
    child.state = tmp_path / 'node'

    @contextmanager
    def watching():
        yield [child]

    monkeypatch.setattr(daemon_guard, 'watching', watching)
    monkeypatch.setattr(node_launch, 'supervised', lambda state: True)
    fixture = daemon_guard.daemons_stop_with_the_test.__wrapped__()
    next(fixture)
    with pytest.raises(pytest.fail.Exception, match='42'):
        next(fixture)


def test_a_supervisor_that_does_not_exit_after_releasing_its_lock_is_reported(monkeypatch, tmp_path):
    owner = SimpleNamespace(pid=42, poll=lambda: None)
    child = daemon_guard.Started('supervisor', owner, tmp_path / 'node')
    ticks = iter([0, node_launch.STOP_WAIT_S + 1])
    monkeypatch.setattr(node_launch, 'supervised', lambda state: False)
    monkeypatch.setattr(daemon_guard, 'time', SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _delay: None))
    assert daemon_guard.remaining_supervisors([child]) == [42]


def test_a_daemon_a_test_starts_is_stopped_with_its_children_when_the_test_ends(tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    (fake / "poolhouse" / "cli").mkdir(parents=True)
    (fake / "poolhouse" / "__init__.py").write_text("")
    (fake / "poolhouse" / "cli" / "__init__.py").write_text("")
    (fake / "poolhouse" / "cli" / "daemon.py").write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "pathlib.Path(sys.argv[-1]).write_text(str(child.pid))\n"
        "time.sleep(120)\n")
    monkeypatch.setenv("PYTHONPATH", str(fake))
    monkeypatch.setattr(jobs.runtime, "available", lambda: None)
    monkeypatch.setattr(jobs.runtime, "python", lambda: sys.executable)
    grandchild = tmp_path / "grandchild.pid"
    with daemon_guard.watching() as started:
        ran = jobs.detach("poolhouse.cli.daemon", [str(grandchild)], log=tmp_path / "daemon.log")
        deadline = time.monotonic() + 20
        while not grandchild.is_file() or not grandchild.read_text():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        child = int(grandchild.read_text())
        assert psutil.pid_exists(ran.pid) and psutil.pid_exists(child)
        assert [child.pid for child in started] == [ran.pid]
    for pid in (ran.pid, child):
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def test_a_process_that_is_not_the_daemon_module_is_not_tracked(tmp_path):
    with daemon_guard.watching() as started:
        jobs.detach("platform", [], log=tmp_path / "other.log")
        assert started == []


def test_a_daemon_is_tracked_by_its_process_handle(tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    (fake / "poolhouse" / "cli").mkdir(parents=True)
    (fake / "poolhouse" / "__init__.py").write_text("")
    (fake / "poolhouse" / "cli" / "__init__.py").write_text("")
    (fake / "poolhouse" / "cli" / "daemon.py").write_text("import time; time.sleep(120)")
    monkeypatch.setenv("PYTHONPATH", str(fake))
    monkeypatch.setattr(jobs.runtime, "available", lambda: None)
    monkeypatch.setattr(jobs.runtime, "python", lambda: sys.executable)
    with daemon_guard.watching() as started:
        ran = jobs.detach("poolhouse.cli.daemon", [], log=tmp_path / "daemon.log")
        assert started[0].pid == ran.pid
        assert isinstance(started[0].process, subprocess.Popen)


def test_a_supervisor_is_tracked_and_stopped_by_its_process_handle(tmp_path, monkeypatch):
    fake = tmp_path / "fake"
    (fake / "poolhouse").mkdir(parents=True)
    (fake / "poolhouse" / "__init__.py").write_text("")
    (fake / "poolhouse" / "node_launch.py").write_text("import time; time.sleep(120)")
    monkeypatch.setenv("PYTHONPATH", str(fake))
    monkeypatch.setattr(jobs.runtime, "available", lambda: None)
    monkeypatch.setattr(jobs.runtime, "python", lambda: sys.executable)
    with daemon_guard.watching() as started:
        ran = jobs.detach("poolhouse.node_launch", ["supervise"], log=tmp_path / "node.log")
        try:
            assert started[0].pid == ran.pid and started[0].kind == 'supervisor'
            assert isinstance(started[0].process, subprocess.Popen)
        finally:
            if not started:
                ran.process.terminate()
                ran.process.wait()
    assert not psutil.pid_exists(ran.pid)


def live_process(process):
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def check_job_descendant(tmp_path, monkeypatch, *, stop):
    fake = tmp_path / 'fake'
    (fake / 'poolhouse' / 'cli').mkdir(parents=True)
    (fake / 'poolhouse' / '__init__.py').write_text('')
    (fake / 'poolhouse' / 'cli' / '__init__.py').write_text('')
    (fake / 'poolhouse' / 'cli' / 'daemon.py').write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        + ("time.sleep(120)\n" if stop else ""))
    monkeypatch.setenv('PYTHONPATH', str(fake))
    monkeypatch.setattr(jobs.runtime, 'available', lambda: None)
    monkeypatch.setattr(jobs.runtime, 'python', lambda: sys.executable)
    marker = tmp_path / 'child'
    descendant = None
    try:
        with daemon_guard.watching():
            ran = jobs.detach('poolhouse.cli.daemon', [str(marker)], log=tmp_path / 'daemon.log')
            deadline = time.monotonic() + 20
            while not marker.exists() or not marker.read_text():
                assert time.monotonic() < deadline
                time.sleep(.01)
            descendant = psutil.Process(int(marker.read_text()))
            if stop:
                jobs.stop_group(ran.pid, grace_s=5)
                while procscan.alive(ran.pid, reap=True) or live_process(descendant):   # the leader reaped, as a run's watcher reaps it, and the group gone
                    assert time.monotonic() < deadline
                    time.sleep(.01)
            else:
                while procscan.alive(ran.pid, reap=True):
                    assert time.monotonic() < deadline
                    time.sleep(.01)
        deadline = time.monotonic() + 5
        while live_process(descendant) and time.monotonic() < deadline:
            time.sleep(.01)
        assert not live_process(descendant)
    finally:
        if descendant is not None and live_process(descendant):
            descendant.kill()


def test_checking_a_finished_job_keeps_ownership_of_its_descendant(tmp_path, monkeypatch):
    check_job_descendant(tmp_path, monkeypatch, stop=False)


def test_stopping_a_recorded_job_keeps_ownership_of_its_descendant(tmp_path, monkeypatch):
    check_job_descendant(tmp_path, monkeypatch, stop=True)


@pytest.fixture(scope="module")
def wider_supervisor(tmp_path_factory):
    """A supervisor a module-scoped fixture starts, as `service_kit.studio_node` and `serve_node.lease_node` start the node of many tests."""
    fake, patches = tmp_path_factory.mktemp("fake"), pytest.MonkeyPatch()
    (fake / "poolhouse").mkdir()
    (fake / "poolhouse" / "__init__.py").write_text("")
    (fake / "poolhouse" / "node_launch.py").write_text("import time; time.sleep(120)")
    patches.setenv("PYTHONPATH", str(fake))
    patches.setattr(jobs.runtime, "available", lambda: None)
    patches.setattr(jobs.runtime, "python", lambda: sys.executable)
    ran = jobs.detach("poolhouse.node_launch", ["supervise", "--state", str(fake / "node")], log=fake / "node.log")
    try:
        yield ran
    finally:
        psutil.Process(ran.pid).kill()
        patches.undo()


def test_a_supervisor_a_module_fixture_starts_while_a_test_runs_is_not_that_tests_to_stop(request):
    """A test that asks for a wider fixture by name (``request.getfixturevalue``) sets it up inside its own guard: the guard stopped the node
    of every later test of the module, which started another, and called each one left running."""
    started = request.getfixturevalue("daemons_stop_with_the_test")
    ran = request.getfixturevalue("wider_supervisor")
    assert started == [] and psutil.pid_exists(ran.pid)
