"""An owned run stops its children without signalling another run."""

import os
import subprocess
import sys
import time

import psutil
import pytest

from poolhouse import owned_process


def alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_cancel_stops_the_owned_group_and_preserves_an_unrelated_process(tmp_path):
    child_file = tmp_path / 'child'
    program = ("import pathlib,subprocess,sys,time; "
               "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)']); "
               "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(120)")
    bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    run = owned_process.start([sys.executable, '-c', program, str(child_file)])
    try:
        deadline = time.monotonic() + 20
        while not child_file.exists():
            assert time.monotonic() < deadline
            time.sleep(.01)
        child = int(child_file.read_text())
        assert alive(child) and bystander.poll() is None
        run.cancel()
        deadline = time.monotonic() + 5
        while alive(child) and time.monotonic() < deadline:
            time.sleep(.01)
        assert not alive(child)
        assert bystander.poll() is None
    finally:
        run.close()
        bystander.terminate()
        bystander.wait()


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_successful_run_reaps_its_lingering_children(tmp_path):
    child_file = tmp_path / 'child'
    program = ("import pathlib,subprocess,sys; "
               "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)']); "
               "pathlib.Path(sys.argv[1]).write_text(str(p.pid))")
    run = owned_process.start([sys.executable, '-c', program, str(child_file)])
    try:
        assert run.wait() == 0
        child = int(child_file.read_text())
        deadline = time.monotonic() + 5
        while alive(child) and time.monotonic() < deadline:
            time.sleep(.01)
        assert not alive(child)
    finally:
        run.close()


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_the_owned_run_preserves_the_exit_status():
    run = owned_process.start([sys.executable, '-c', 'raise SystemExit(7)'])
    assert run.wait() == 7
    assert run.returncode == 7


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_a_reaped_leader_cannot_authorize_a_group_signal(monkeypatch):
    run = owned_process.start([sys.executable, '-c', 'pass'])
    run.process.wait()
    sent = []
    monkeypatch.setattr(os, 'killpg', lambda *args: sent.append(args))
    with pytest.raises(ChildProcessError):
        run.close()
    assert not sent
