"""Test daemons are stopped by their owning fixture."""

import sys
import time

import daemon_guard
import psutil

from poolhouse import jobs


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
        assert started == [ran.pid]
    for pid in (ran.pid, child):
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def test_a_process_that_is_not_the_daemon_module_is_not_tracked(tmp_path):
    with daemon_guard.watching() as started:
        jobs.detach("platform", [], log=tmp_path / "other.log")
        assert started == []
