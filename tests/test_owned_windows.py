"""Windows runs own a job containing their descendants."""

import subprocess
import sys
import time
from types import SimpleNamespace

import pytest


def test_the_suspended_child_joins_the_job_before_it_runs(monkeypatch):
    from poolhouse import owned_windows

    events = []
    api = SimpleNamespace(AssignProcessToJobObject=lambda job, process: events.append(("assign", job, process)) or 1)
    child = SimpleNamespace(_handle=88)
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setattr(owned_windows, "_job", lambda api: 42)
    monkeypatch.setattr(owned_windows, "_resume", lambda handle: events.append(("resume", handle)), raising=False)
    monkeypatch.setattr(owned_windows.platform, "start_grouped",
                        lambda argv, **kwargs: events.append(("start", argv, kwargs)) or child)
    owner = owned_windows.start(["program"], creationflags=16)
    assert owner.process is child
    assert events == [("start", ["program"], {"creationflags": 20}), ("assign", 42, 88), ("resume", 88)]


def test_a_child_that_cannot_join_the_job_is_ended_and_reaped(monkeypatch):
    from poolhouse import owned_windows

    events = []
    api = SimpleNamespace(AssignProcessToJobObject=lambda job, process: 0,
                          CloseHandle=lambda handle: events.append(("close", handle)))
    child = SimpleNamespace(_handle=88, poll=lambda: None, kill=lambda: events.append("kill"),
                            wait=lambda: events.append("wait"))
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setattr(owned_windows, "_job", lambda api: 42)
    monkeypatch.setattr(owned_windows.platform, "start_grouped", lambda argv, **kwargs: child)
    monkeypatch.setattr(owned_windows, "_check", lambda value: (_ for _ in ()).throw(OSError("assignment failed")))
    with pytest.raises(OSError, match="assignment failed"):
        owned_windows.start(["program"])
    assert events == ["kill", ("close", 42), "wait"]


def test_a_child_that_cannot_resume_is_ended_and_reaped(monkeypatch):
    from poolhouse import owned_windows

    events = []
    api = SimpleNamespace(AssignProcessToJobObject=lambda job, process: 1,
                          CloseHandle=lambda handle: events.append(("close", handle)))
    child = SimpleNamespace(_handle=88, poll=lambda: None, kill=lambda: events.append("kill"),
                            wait=lambda: events.append("wait"))
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setattr(owned_windows, "_job", lambda api: 42)
    monkeypatch.setattr(owned_windows.platform, "start_grouped", lambda argv, **kwargs: child)
    monkeypatch.setattr(owned_windows, "_resume", lambda handle: (_ for _ in ()).throw(OSError("resume failed")))
    with pytest.raises(OSError, match="resume failed"):
        owned_windows.start(["program"])
    assert events == ["kill", ("close", 42), "wait"]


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
