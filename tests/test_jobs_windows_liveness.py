"""A Windows status query inspects handles and never sends a console signal."""

import os
import subprocess
import sys
import types

import pytest

from poolhouse import procscan, win32


@pytest.mark.skipif(os.name != "nt", reason="native Windows process wait state")
def test_exited_process_with_code_259_is_not_alive_while_its_handle_is_kept():
    # Retain the native process handle after waiting: the exited process object still exists.
    with subprocess.Popen([sys.executable, "-c", "raise SystemExit(259)"],
                          creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) as child:
        assert child.wait(timeout=10) == 259
        assert not win32.process_alive(child.pid)
        assert not procscan.alive(child.pid, reap=True)


def test_an_unavailable_wait_state_is_not_reported_as_a_dead_process(monkeypatch):
    closed = []
    kernel = types.SimpleNamespace(OpenProcess=lambda *_args: 7,
                                   WaitForSingleObject=lambda *_args: 0xFFFFFFFF,
                                   CloseHandle=closed.append)
    monkeypatch.setattr(win32, "_k32", lambda: kernel)
    monkeypatch.setattr(win32, "_last_error", lambda: 6)
    with pytest.raises(OSError, match="cannot inspect process wait state"):
        win32.process_alive(4711)
    assert closed == [7]


@pytest.mark.parametrize("alive", [False, True])
def test_windows_liveness_uses_the_native_probe_without_signaling(monkeypatch, alive):
    def no_signal(*_args):
        raise AssertionError("a liveness query sent a signal")

    def no_wait(*_args):
        raise AssertionError("a Windows status query attempted POSIX reaping")

    seen = []
    monkeypatch.setattr(procscan, "os", types.SimpleNamespace(name="nt", kill=no_signal, waitpid=no_wait))
    monkeypatch.setattr(procscan, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(win32, "process_alive", lambda pid: seen.append(pid) or alive)
    assert procscan.alive(4711, reap=True) is alive
    assert seen == [4711]


@pytest.mark.skipif(os.name != "nt", reason="native Windows handle query")
def test_windows_status_leaves_the_job_and_an_unrelated_process_running(tmp_path, monkeypatch):
    # Plumbing children, owned by this test; neither runs a model nor shares the parent console group.
    children = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                 creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
                for _ in range(2)]
    try:
        job, unrelated = children
        with monkeypatch.context() as patch:
            patch.setattr(os, "kill", lambda *_args: pytest.fail("status attempted to send a signal"))
            assert procscan.alive(job.pid, reap=True)
            assert procscan.alive(unrelated.pid, reap=True)
        assert job.poll() is None and unrelated.poll() is None
        job.terminate()
        job.wait(timeout=10)
        assert not procscan.alive(job.pid, reap=True)
        assert unrelated.poll() is None
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
