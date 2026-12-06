"""Windows runs own a job containing their descendants."""

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.skipif(sys.platform != 'win32', reason='requires a Windows job object')
def test_a_supervisor_finishing_after_releasing_its_lock_is_not_reported_as_leaked(tmp_path, monkeypatch):
    import daemon_guard

    from poolhouse import node_launch, owned_process

    state = tmp_path / 'node'
    state.mkdir()
    ready, release, released = (tmp_path / name for name in ('ready', 'release', 'released'))
    script = (
        'import pathlib,sys,time\n'
        'from poolhouse.lock import only_one\n'
        'state,ready,release,released=map(pathlib.Path,sys.argv[1:])\n'
        'with only_one(state / "supervisor.lock", note="node supervisor"):\n'
        ' ready.touch()\n'
        ' while not release.exists(): time.sleep(.01)\n'
        'released.touch()\n'
        'time.sleep(2)\n'
    )
    owner = owned_process.start([sys.executable, '-c', script, str(state), str(ready), str(release), str(released)],
                                env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')})
    try:
        deadline = time.monotonic() + 20
        while not ready.exists():
            assert owner.poll() is None and time.monotonic() < deadline
            time.sleep(.01)
        assert node_launch.supervised(state)
        release.touch()
        while not released.exists():
            assert owner.poll() is None and time.monotonic() < deadline
            time.sleep(.01)
        assert owner.poll() is None and not node_launch.supervised(state)
        child = daemon_guard.Started('supervisor', owner, state)

        @contextmanager
        def watching():
            yield [child]

        monkeypatch.setattr(daemon_guard, 'watching', watching)
        fixture = daemon_guard.daemons_stop_with_the_test.__wrapped__()
        next(fixture)
        with pytest.raises(StopIteration):
            next(fixture)
        assert owner.poll() == 0
    finally:
        owner.cancel()


def intercepted_launch(self):
    return _winapi.CreateProcess(self._job)  # noqa: F821


def test_atomic_create_receives_original_process_arguments_and_job(monkeypatch):
    from poolhouse import owned_winlaunch

    seen = []
    monkeypatch.setattr(owned_winlaunch, "_create", lambda job, *args: seen.append((job, args)) or (1, 2, 3, 4))
    underlying = SimpleNamespace(CloseHandle=object())
    proxy = owned_winlaunch._WinApi(underlying, 42)
    args = ("exe", '"exe" "two words"', None, None, True, 16, {"A": "value"}, "cwd", object())
    assert proxy.CreateProcess(*args) == (1, 2, 3, 4)
    assert seen == [(42, args)] and proxy.CloseHandle is underlying.CloseHandle


def test_concurrent_launches_keep_their_own_jobs(monkeypatch):
    from poolhouse import owned_winlaunch

    sync = threading.Barrier(2)
    results = []
    monkeypatch.setattr(subprocess.Popen, "_execute_child", intercepted_launch)
    monkeypatch.setitem(sys.modules, "_winapi", SimpleNamespace())

    def create(job, marker):
        sync.wait(timeout=10)
        results.append((job, marker))

    monkeypatch.setattr(owned_winlaunch, "_create", create)
    workers = []
    for job in (42, 43):
        instance = object.__new__(owned_winlaunch._Process)
        instance._job = job
        instance._child_created = False
        workers.append(threading.Thread(target=instance._execute_child))
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive()
    assert sorted(results) == [(42, 42), (43, 43)]


def test_create_passes_job_and_standard_handles_in_one_process_creation(monkeypatch):
    from poolhouse import owned_winlaunch

    events = []

    def initialize(pointer, count, flags, size):
        ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t))[0] = 128
        events.append(("initialize", bool(pointer), count))
        return 1

    def update(*args):
        _attributes, _flags, kind, values, size, _previous, _returned = args
        values = ctypes.cast(values, ctypes.POINTER(owned_winlaunch.wintypes.HANDLE))
        events.append(("attribute", kind, tuple(values[i] for i in range(size // ctypes.sizeof(owned_winlaunch.wintypes.HANDLE)))))
        return 1

    def create(*args):
        exe, command, _proc, _thread, inherit, flags, _environment, cwd, startup, result = args
        info = ctypes.cast(startup, ctypes.POINTER(owned_winlaunch._StartupInfoEx)).contents
        output = ctypes.cast(result, ctypes.POINTER(owned_winlaunch._ProcessInfo)).contents
        events.append(("create", exe, command.value, inherit, flags, cwd,
                       info.StartupInfo.hStdInput, info.StartupInfo.hStdOutput, info.StartupInfo.hStdError))
        output.hProcess, output.hThread, output.dwProcessId, output.dwThreadId = 51, 52, 53, 54
        return 1

    api = SimpleNamespace(InitializeProcThreadAttributeList=initialize, UpdateProcThreadAttribute=update,
                          CreateProcessW=create, DeleteProcThreadAttributeList=lambda attributes: events.append(("delete",)))
    monkeypatch.setattr(owned_winlaunch, "_api", lambda: api)
    startup = SimpleNamespace(lpAttributeList={"handle_list": [11, 12]}, dwFlags=256, wShowWindow=0,
                              hStdInput=10, hStdOutput=11, hStdError=12)
    assert owned_winlaunch._create(42, "python", 'python "two words"', None, None, True, 16,
                                   {"X": "value"}, "cwd", startup) == (51, 52, 53, 54)
    assert events == [("initialize", False, 2), ("initialize", True, 2), ("attribute", 0x2000D, (42,)),
                      ("attribute", 0x20002, (11, 12)),
                      ("create", "python", 'python "two words"', True, 16 | 0x80000 | 0x400, "cwd", 10, 11, 12),
                      ("delete",)]


def test_environment_keeps_the_last_case_insensitive_name_and_validates_entries():
    from poolhouse import owned_winlaunch

    block = owned_winlaunch._environment({"Path": "old", "PATH": "new", "B": "value"})
    assert block[:].startswith("B=value\0PATH=new\0\0")
    for invalid in ({"": "x"}, {"a=b": "x"}, {"a": "x\0y"}, {"a": b"bytes"}):
        with pytest.raises((ValueError, TypeError)):
            owned_winlaunch._environment(invalid)


@pytest.mark.parametrize("index", [0, 1, 7])
def test_create_rejects_embedded_nul_in_paths_and_command(monkeypatch, index):
    from poolhouse import owned_winlaunch

    monkeypatch.setattr(owned_winlaunch, "_api", lambda: pytest.fail("native call started"))
    args = ["program", "program arg", None, None, False, 0, None, "cwd", object()]
    args[index] += "\0suffix"
    with pytest.raises(ValueError, match="embedded null character"):
        owned_winlaunch._create(42, *args)


def test_start_creates_the_process_in_the_job(monkeypatch):
    from poolhouse import owned_windows

    events = []
    api = SimpleNamespace(CloseHandle=lambda handle: events.append(("close", handle)))
    child = object()
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setattr(owned_windows, "_job", lambda api: 42)
    monkeypatch.setattr(owned_windows.owned_winlaunch, "start",
                        lambda job, argv, **kwargs: events.append((job, argv, kwargs)) or child)
    owner = owned_windows.start(["program"], creationflags=16)
    assert owner.process is child
    assert events == [(42, ["program"], {"creationflags": 16})]


def test_start_closes_the_job_when_process_creation_fails(monkeypatch):
    from poolhouse import owned_windows

    events = []
    api = SimpleNamespace(CloseHandle=lambda handle: events.append(handle))
    monkeypatch.setattr(owned_windows, "_kernel", lambda: api)
    monkeypatch.setattr(owned_windows, "_job", lambda api: 42)
    monkeypatch.setattr(owned_windows.owned_winlaunch, "start",
                        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("creation failed")))
    with pytest.raises(OSError, match="creation failed"):
        owned_windows.start(["program"])
    assert events == [42]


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
def test_native_job_ends_its_child_when_the_owner_crashes(tmp_path):
    import psutil

    from poolhouse import owned_windows

    child_file = tmp_path / "child.pid"
    ready_file = tmp_path / "ready"
    child_code = ("import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
                  "time.sleep(120)")
    owner_code = ("import os,pathlib,sys,time; from poolhouse import owned_windows; "
                  "owned_windows.start([sys.executable,'-c',sys.argv[1],sys.argv[2]]); "
                  "p=pathlib.Path(sys.argv[2]); "
                  "exec('while not p.exists():\\n time.sleep(.05)'); "
                  "pathlib.Path(sys.argv[3]).write_text('ready'); time.sleep(.5); os._exit(0)")
    env = {**os.environ, "PYTHONPATH": str(Path(owned_windows.__file__).resolve().parents[1])}
    owner = subprocess.Popen([sys.executable, "-c", owner_code, child_code, str(child_file), str(ready_file)], env=env)
    try:
        deadline = time.monotonic() + 20
        while not ready_file.exists():
            assert owner.poll() is None and time.monotonic() < deadline
            time.sleep(.05)
        child = psutil.Process(int(child_file.read_text()))
        assert owner.wait(timeout=10) == 0
        child.wait(timeout=10)
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows job objects")
@pytest.mark.parametrize("pipe", [True, False])
def test_native_launch_preserves_streams_arguments_environment_and_cwd(tmp_path, pipe):
    from poolhouse import owned_windows

    command = [sys.executable, "-c", "import json,os,sys; print(json.dumps([sys.argv[1],os.environ['OWNED_TEST'],os.getcwd()])); "
               "print('stderr line',file=sys.stderr)", "two words"]
    env = {**os.environ, "OWNED_TEST": "value"}
    with (tmp_path / "output").open("w+b") as output:
        owner = owned_windows.start(command, cwd=tmp_path, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE if pipe else output, stderr=subprocess.STDOUT,
                                    close_fds=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            if pipe:
                captured = owner.process.communicate(timeout=10)[0]
            else:
                assert owner.wait(timeout=10) == 0
                output.seek(0)
                captured = output.read()
            assert owner.returncode == 0
            lines = captured.decode().splitlines()
            data = next(json.loads(line) for line in lines if line.startswith("["))
            assert data == ["two words", "value", str(tmp_path)] and "stderr line" in lines
        finally:
            owner.close()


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


def test_concurrent_cancel_does_not_use_a_closed_job_handle():
    import threading

    from poolhouse import owned_windows

    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()
    events = []

    def terminate(handle):
        events.append(('begin', handle))
        entered.set()
        assert release.wait(5)
        events.append(('end', handle))

    process = SimpleNamespace(wait=lambda: events.append(('wait', 123)))
    owner = owned_windows.OwnedProcess(process, 123, terminate_job=terminate,
                                       close_handle=lambda handle: events.append(('close', handle)))
    cancel = threading.Thread(target=owner.cancel)
    close = threading.Thread(target=lambda: (owner.close(), closed.set()))
    try:
        cancel.start()
        assert entered.wait(5)
        close.start()
        closed.wait(.2)
        release.set()
        cancel.join(5)
        close.join(5)
        assert not cancel.is_alive() and not close.is_alive()
        assert events == [('begin', 123), ('end', 123), ('wait', 123), ('close', 123)]
    finally:
        release.set()
        cancel.join(5)
        if close.ident is not None:
            close.join(5)
        owner.close()


def test_failed_job_close_keeps_owned_handle_for_retry():
    from poolhouse import owned_windows

    attempts = []

    def close(handle):
        attempts.append(handle)
        if len(attempts) == 1:
            raise OSError('close failed')

    owner = owned_windows.OwnedProcess(object(), 123, close_handle=close)
    with pytest.raises(OSError, match='close failed'):
        owner.close()
    owner.close()
    assert attempts == [123, 123]


def test_cancel_reports_termination_error_when_close_also_fails():
    from poolhouse import owned_windows

    def terminate(_handle):
        raise OSError('termination failed')

    def close(_handle):
        raise OSError('close failed')

    owner = owned_windows.OwnedProcess(object(), 123, terminate_job=terminate, close_handle=close)
    with pytest.raises(OSError, match='termination failed') as raised:
        owner.cancel()
    assert any('close failed' in note for note in raised.value.__notes__)


def test_cancel_reports_close_failure_inside_an_unrelated_exception_handler():
    from poolhouse import owned_windows

    def close(_handle):
        raise OSError('close failed')

    owner = owned_windows.OwnedProcess(SimpleNamespace(wait=lambda: None), 123,
                                       terminate_job=lambda _handle: None, close_handle=close)
    try:
        raise ValueError('unrelated')
    except ValueError:
        with pytest.raises(OSError, match='close failed'):
            owner.cancel()
