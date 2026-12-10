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

@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_concurrent_cancel_and_close_do_not_signal_after_reaping(monkeypatch):
    """Only the retained run may be signalled, even when callers race."""
    import signal
    import threading

    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    late = []
    bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    run = owned_process.start([sys.executable, '-c', 'import time; time.sleep(120)'])
    signal_group = run._signal

    def controlled_signal(number):
        if number == signal.SIGTERM:
            entered.set()
            assert release.wait(5)
            if run._closed:
                late.append(number)
                return
        signal_group(number)

    monkeypatch.setattr(run, '_signal', controlled_signal)
    cancel = threading.Thread(target=run.cancel)
    close = threading.Thread(target=lambda: (run.close(), closed.set()))
    try:
        cancel.start()
        assert entered.wait(5)
        close.start()
        closed.wait(.2)
        release.set()
        cancel.join(5)
        close.join(5)
        assert not cancel.is_alive() and not close.is_alive()
        assert not late
        assert bystander.poll() is None
    finally:
        release.set()
        cancel.join(5)
        if close.ident is not None:
            close.join(5)
        run.close()
        bystander.terminate()
        bystander.wait()


def test_simultaneous_cleanup_preserves_an_unrelated_process():
    """Exercise real run handles and a real bystander on each supported platform."""
    import threading

    run = owned_process.start([sys.executable, '-c', 'import time; time.sleep(120)'])
    bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    barrier = threading.Barrier(6)
    errors = []

    def stop(index):
        try:
            barrier.wait(timeout=5)
            (run.cancel if index % 2 else run.close)()
        except (OSError, RuntimeError, ValueError) as error:
            errors.append(error)

    callers = [threading.Thread(target=stop, args=(index,)) for index in range(6)]
    try:
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(15)
        assert not any(caller.is_alive() for caller in callers)
        assert not errors
        assert run.process.wait(timeout=5) is not None
        assert bystander.poll() is None
    finally:
        run.close()
        bystander.terminate()
        bystander.wait()


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_the_leader_is_reaped_when_the_group_cannot_be_signalled_or_verified(monkeypatch):
    """A leader that ended on its own is no zombie afterwards, also when the signal to its group is refused and the group cannot be verified."""
    run = owned_process.start([sys.executable, '-c', 'pass'], stdout=subprocess.PIPE)
    while run.poll() is None:
        time.sleep(.02)
    monkeypatch.setattr(owned_process.os, 'killpg', lambda *_: (_ for _ in ()).throw(PermissionError('refused')))
    monkeypatch.setattr(owned_process.darwin_group, 'quiescent', lambda _p: (_ for _ in ()).throw(OSError('the group could not be verified')))
    with pytest.raises(OSError):
        run.close()
    assert run.process.returncode is not None, 'the leader was left unreaped'
    assert not alive(run.pid) or psutil.Process(run.pid).status() != psutil.STATUS_ZOMBIE
