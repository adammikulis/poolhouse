"""Windows runs own a job containing their descendants."""

import subprocess
import sys
import time
from types import SimpleNamespace

import pytest


def test_owned_job_closes_once_and_refuses_to_signal_after_close():
    from poolhouse import owned_windows

    calls = []
    owner = owned_windows.OwnedProcess(object(), 123, terminate_job=lambda handle: calls.append(("terminate", handle)),
                                       close_handle=lambda handle: calls.append(("close", handle)))
    owner.terminate()
    owner.close()
    owner.close()
    with pytest.raises(ValueError):
        owner.kill()
    assert calls == [("terminate", 123), ("close", 123)]


def test_cancel_waits_for_the_owned_process_and_releases_the_job():
    from poolhouse import owned_windows

    calls = []
    process = SimpleNamespace(wait=lambda: calls.append('wait'))
    owner = owned_windows.OwnedProcess(process, 123, terminate_job=lambda handle: calls.append(('terminate', handle)),
                                       close_handle=lambda handle: calls.append(('close', handle)))
    owner.cancel()
    owner.cancel()
    assert calls == [('terminate', 123), 'wait', ('close', 123)]


def test_bootstrap_starts_the_command_only_after_joining_the_job(monkeypatch):
    from poolhouse import owned_windows

    calls = []
    api = SimpleNamespace(GetCurrentProcess=lambda: 55,
                          AssignProcessToJobObject=lambda job, process: calls.append(("join", job, process)) or 1,
                          CloseHandle=lambda job: calls.append(("close", job)) or 1)
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=lambda handle, flags: 7))
    monkeypatch.setattr(owned_windows.os, "write", lambda fd, data: calls.append(("ready", fd, data)))
    monkeypatch.setattr(owned_windows.os, "close", lambda fd: calls.append(("close pipe", fd)))
    monkeypatch.setattr(owned_windows.subprocess, "call", lambda argv: calls.append(("run", argv)) or 0)
    assert owned_windows._bootstrap(42, 43, ["program"]) == 0
    assert calls == [("join", 42, 55), ("close", 42), ("ready", 7, b"1"), ("close pipe", 7), ("run", ["program"])]


def test_bootstrap_does_not_run_a_command_when_job_assignment_fails(monkeypatch):
    from poolhouse import owned_windows

    api = SimpleNamespace(GetCurrentProcess=lambda: 55, AssignProcessToJobObject=lambda job, process: 0)
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=lambda handle, flags: 7))
    monkeypatch.setattr(owned_windows.os, "close", lambda fd: None)
    monkeypatch.setattr(owned_windows, "_check", lambda ok: (_ for _ in ()).throw(OSError("assignment failed")))
    monkeypatch.setattr(owned_windows.subprocess, "call", lambda argv: pytest.fail("command started"))
    with pytest.raises(OSError, match="assignment failed"):
        owned_windows._bootstrap(42, 43, ["program"])


@pytest.mark.parametrize("ack, expected", [(b"1", "success"), (b"", "failure")])
def test_start_handles_bootstrap_acknowledgement_and_closes_owned_handles(monkeypatch, ack, expected):
    from poolhouse import owned_windows

    closed = []
    waited = []
    api = SimpleNamespace(CloseHandle=lambda handle: closed.append(handle) or 1)
    proc = SimpleNamespace(wait=lambda **kwargs: waited.append(True), poll=lambda: 1)
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setattr(owned_windows, "_job", lambda api: 42)
    monkeypatch.setattr(owned_windows, "_inheritable", lambda api, job: 43)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: 44))
    monkeypatch.setattr(owned_windows.os, "pipe", lambda: (10, 11))
    monkeypatch.setattr(owned_windows.os, "set_handle_inheritable", lambda handle, value: None, raising=False)
    monkeypatch.setattr(owned_windows.os, "close", lambda fd: None)
    monkeypatch.setattr(owned_windows.os, "read", lambda fd, size: ack)
    monkeypatch.setattr(owned_windows.subprocess, "STARTUPINFO", lambda: SimpleNamespace(lpAttributeList=None), raising=False)
    monkeypatch.setattr(owned_windows.subprocess, "Popen", lambda argv, **kwargs: proc)
    if expected == "success":
        owner = owned_windows.start(["program"])
        assert owner.process is proc and closed == [43]
        monkeypatch.setattr(owner, "_close_handle", lambda handle: closed.append(handle))
        owner.close()
    else:
        with pytest.raises(OSError, match="could not join"):
            owned_windows.start(["program"])
        assert waited
    assert closed == [43, 42]


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows job objects")
def test_windows_job_ends_descendants_and_leaves_an_unrelated_process(tmp_path):
    from poolhouse import owned_windows

    marker = tmp_path / "child.pid"
    target = tmp_path / "target.py"
    target.write_text(
        "import pathlib, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
        "time.sleep(120)\n"
    )
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    owner = owned_windows.start([sys.executable, str(target), str(marker)])
    try:
        deadline = time.monotonic() + 20
        while not marker.exists():
            assert owner.process.poll() is None
            assert time.monotonic() < deadline
            time.sleep(.05)
        import psutil
        child = psutil.Process(int(marker.read_text()))
        owner.kill()
        owner.process.wait(timeout=10)
        child.wait(timeout=10)
        assert unrelated.poll() is None
    finally:
        owner.close()
        unrelated.terminate()
        unrelated.wait(timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows job objects")
def test_closing_a_completed_job_stops_its_lingering_descendant(tmp_path):
    import psutil

    from poolhouse import owned_windows

    marker = tmp_path / "child.pid"
    target = tmp_path / "target.py"
    target.write_text(
        "import pathlib, subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
    )
    owner = owned_windows.start([sys.executable, str(target), str(marker)])
    try:
        assert owner.wait(timeout=10) == 0
        child = psutil.Process(int(marker.read_text()))
        assert child.is_running()
        owner.close()
        child.wait(timeout=10)
        assert owner.poll() == 0
    finally:
        owner.close()
