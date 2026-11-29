"""The test runner runs where there is no fcntl, no process group and no Unix socket: native Windows."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import envcheck  # noqa: E402
import testjobs  # noqa: E402
import testqueue  # noqa: E402
import testreap  # noqa: E402
import testreuse_run as run  # noqa: E402
import testreuse_store as storage  # noqa: E402
import testslots  # noqa: E402
from node_kit import WorkspaceNode  # noqa: E402

from poolhouse import files  # noqa: E402

POSIX_ONLY = {"fcntl", "pty", "termios", "resource", "pwd", "grp"}
"""Standard-library modules that exist on POSIX and not on Windows: importing one at module level ends a run there before its first test."""


def loaded_before_a_test_runs() -> set[Path]:
    """The scripts and test kits the runner and the conftest import at module level (what ``src`` holds is not walked)."""
    todo, seen = [ROOT / "scripts" / "test", ROOT / "tests" / "conftest.py", ROOT / "tests" / "node_kit.py"], set()
    while todo:
        path = todo.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        for dotted in envcheck.imports_of(path):
            local = envcheck.local_module(ROOT, path, dotted)
            if local is not None and local.relative_to(ROOT).parts[0] != "src":
                todo.append(local)
    return seen


def test_the_runner_and_the_kits_it_loads_import_no_module_only_posix_has():
    found = {str(path.relative_to(ROOT)): sorted({name.split(".")[0] for name in envcheck.imports_of(path)} & POSIX_ONLY)
             for path in loaded_before_a_test_runs()}
    assert {name: modules for name, modules in found.items() if modules} == {}


@pytest.mark.parametrize("held", ["jobs", "reuse"])
def test_the_job_table_and_the_reuse_store_let_one_process_in_at_a_time(tmp_path, held):
    table = testjobs.Jobs(tmp_path) if held == "jobs" else storage.Store(tmp_path)
    inside = threading.Event()

    def second():
        with table.locked():
            inside.set()

    with table.locked():
        waiter = threading.Thread(target=second, daemon=True)
        waiter.start()
        assert not inside.wait(0.4)
    waiter.join(10)
    assert inside.is_set()


def ended(pid: int) -> bool:
    """Whether the process is gone (a process that has exited and is not waited for counts as gone)."""
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def test_ending_a_runner_ends_what_it_started(tmp_path):
    made = tmp_path / "child.pid"
    program = ("import subprocess, sys, time; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
               f"open({str(made)!r}, 'w').write(str(c.pid)); time.sleep(120)")
    runner = subprocess.Popen([sys.executable, "-c", program])
    try:
        deadline = time.monotonic() + 30
        while not made.is_file() or not made.read_text():
            assert time.monotonic() < deadline
            time.sleep(0.05)
        child = int(made.read_text())
        testjobs.end_tree(runner.pid)
        runner.wait(timeout=30)
        deadline = time.monotonic() + 10
        while not ended(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ended(child)
    finally:
        runner.kill()
        runner.wait()


def test_a_runner_that_is_gone_is_a_lookup_error_and_not_a_crash():
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    with pytest.raises(ProcessLookupError):
        testjobs.end_tree(gone.pid)


def test_a_runner_is_stopped_the_way_the_platform_stops_one(monkeypatch):
    seen = []
    if os.name == "nt":
        monkeypatch.setattr(testjobs, "end_tree", lambda pid, started=None: seen.append((pid, started)))
    else:
        monkeypatch.setattr(os, "kill", lambda pid, number: seen.append((pid, number)))
    testjobs.stop(4242, 1234.5)
    assert seen == ([(4242, 1234.5)] if os.name == "nt" else [(4242, signal.SIGTERM)])


@pytest.fixture
def reused_pid(monkeypatch):
    """Five processes the test starts, one after another, the process table as Windows keeps it, and a `kill` that only writes down whom it
    would end. The runner started `child`, which started `grandchild`, which started `leaf`. Pid ``stranger`` was the child's before: its
    parent was an unrelated process of that pid, so it began after the runner and before the child that now has the pid, and Windows
    still lists it under that pid. Nothing else of the table is faked: psutil walks it and reads every start time from the processes."""
    sleeping = "import time; time.sleep(120)"
    started = []
    for _ in range(5):                  # runner, stranger, child, grandchild, leaf
        started.append(subprocess.Popen([sys.executable, "-c", sleeping]))
        time.sleep(0.25)                # a start time differs from the last by more than the clock's tick
    runner, stranger, child, grandchild, leaf = (one.pid for one in started)
    table = {runner: 0, child: runner, grandchild: child, leaf: grandchild, stranger: child}
    killed = []
    monkeypatch.setattr(psutil, "_ppid_map", lambda: dict(table))
    monkeypatch.setattr(psutil.Process, "kill", lambda self: killed.append(self.pid))
    try:
        yield SimpleNamespace(runner=runner, stranger=stranger, child=child, grandchild=grandchild, leaf=leaf, killed=killed)
    finally:
        for one in started:
            one.kill()
            one.wait()


def test_a_process_that_began_before_its_parent_is_not_taken_for_its_child(reused_pid):
    top = psutil.Process(reused_pid.runner)
    assert [found.pid for found in testjobs.tree_below(top)] == [reused_pid.runner, reused_pid.child, reused_pid.grandchild, reused_pid.leaf]
    assert reused_pid.stranger in {found.pid for found in top.children(recursive=True)}   # what the walk replaced let it in


def test_ending_a_tree_ends_only_what_was_started_below_it(reused_pid):
    testjobs.end_tree(reused_pid.runner, psutil.Process(reused_pid.runner).create_time())
    assert reused_pid.killed == [reused_pid.leaf, reused_pid.grandchild, reused_pid.child, reused_pid.runner]


def test_a_pid_that_is_another_process_now_is_not_ended_nor_is_anything_below_it(reused_pid):
    with pytest.raises(ProcessLookupError):
        testjobs.end_tree(reused_pid.runner, psutil.Process(reused_pid.runner).create_time() + 500)
    assert reused_pid.killed == []


def test_the_signals_that_end_a_run_are_the_ones_this_platform_has():
    assert signal.SIGTERM in testjobs.STOP_SIGNALS
    assert all(isinstance(number, signal.Signals) for number in testjobs.STOP_SIGNALS)


def test_a_test_process_is_ended_without_a_process_group_where_there_is_none(monkeypatch):
    sent = []
    for name in ("getpgid", "killpg"):
        monkeypatch.delattr(os, name, raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, number: sent.append((pid, number)))
    assert testreap.stop(4242) is True
    assert sent == [(4242, signal.SIGTERM)]


def test_the_admission_server_loads_where_python_has_no_unix_sockets(monkeypatch):
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    spec = importlib.util.spec_from_file_location("testslots_rpc_without_unix", SCRIPTS / "testslots_rpc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.AF_UNIX is None
    assert module.Admission.address_family != module.AF_UNIX


def test_the_run_record_is_removed_when_the_run_ends(tmp_path):
    record = testqueue.RunRecord(tmp_path, "pytest", "interactive", None, 1)
    assert list(tmp_path.glob("*.run"))
    record.close()
    assert not list(tmp_path.glob("*.run"))


def test_the_interpreter_of_a_run_keeps_the_path_it_was_given_when_it_lives_inside_the_checkout(tmp_path):
    """A venv in the checkout: spelled from the root (`.venv/Scripts/python.exe`) Windows cannot start it."""
    program = tmp_path / ".venv" / "Scripts" / "python.exe"
    program.parent.mkdir(parents=True)
    program.write_text("")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("")
    session = run.Session(tmp_path, [str(program), "-m", "pytest", str(tmp_path / "tests" / "test_x.py")],
                          [str(tmp_path / "tests" / "test_x.py")], storage.Store(tmp_path / "store"))
    assert session.command == [str(program), "-m", "pytest", "tests/test_x.py"]


def test_a_test_that_needs_a_pseudo_terminal_is_skipped_on_windows_with_the_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    node = WorkspaceNode(tmp_path, None, tmp_path / "node")
    with pytest.raises(pytest.skip.Exception, match="no pty, fcntl or termios"):
        node.terminal("whoami")


def test_the_broker_replaces_its_pass_record_while_another_run_is_reading_it(tmp_path):
    """Fourteen workers ask the broker at once and each reads the last pass while the next is written over it; Windows refused the
    replace of a file another process had open, and the run ended in an internal error."""
    testslots._write_allocation(tmp_path, SimpleNamespace(cap=4, used=1, waiting=[]))
    with files.reading(tmp_path / testslots.ALLOCATION) as reader:
        testslots._write_allocation(tmp_path, SimpleNamespace(cap=5, used=2, waiting=[]))
        assert json.load(reader)["cap"] == 4
    assert testslots._load(tmp_path / testslots.ALLOCATION)["cap"] == 5


def test_writing_the_pass_record_closes_no_descriptor_a_lock_may_hold_the_number_of(tmp_path, monkeypatch):
    """A temporary file made with `mkstemp` and closed with `os.close` can be handed the number of a lock descriptor closed just before,
    and a test that counts the closes of each lock descriptor sees it twice (tests/test_testslots_holds.py)."""
    closed = []
    real = os.close
    monkeypatch.setattr(os, "close", lambda descriptor: (closed.append(descriptor), real(descriptor))[1])
    testslots._write_allocation(tmp_path, SimpleNamespace(cap=4, used=1, waiting=[]))
    assert closed == []
    assert testslots._load(tmp_path / testslots.ALLOCATION)["cap"] == 4


def test_a_lease_whose_descriptor_could_not_be_made_shared_closes_the_number_it_had_closed_no_second_time(tmp_path, monkeypatch):
    """On Windows the file `mkstemp` opened is closed and opened again with delete sharing; when that fails, the number the first close
    freed may be another file's by then, and closing it again closed that."""
    closed = []
    real = os.close

    def broken(path):
        raise OSError("the file cannot be opened with delete sharing")

    monkeypatch.setattr(testslots.sys, "platform", "win32")
    monkeypatch.setattr(testslots, "_delete_shared_descriptor", broken)
    monkeypatch.setattr(os, "close", lambda descriptor: (closed.append(descriptor), real(descriptor))[1])
    with pytest.raises(OSError, match="delete sharing"):
        testslots._publish(tmp_path / "1.slot", {"token": "t"})
    assert len(closed) == 1 and not list(tmp_path.iterdir())
