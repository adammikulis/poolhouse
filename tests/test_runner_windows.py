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


class Table:
    """A faked process table with psutil's own `children` over a faked ppid map: Windows keeps a dead parent's pid as the ppid of its
    children, so after a pid is reused the old process's orphans are listed under the new one."""

    def __init__(self, rows: dict[int, tuple[int, float]]):
        self.rows, self.killed = rows, []

    def process(self, pid: int):
        if pid not in self.rows:
            raise psutil.NoSuchProcess(pid)
        return Fake(self, pid)


class Fake:
    def __init__(self, table: Table, pid: int):
        self.table, self.pid = table, pid

    def create_time(self) -> float:
        return self.table.rows[self.pid][1]

    def kill(self) -> None:
        self.table.killed.append(self.pid)

    def children(self, recursive: bool = False) -> list:
        rows, found = self.table.rows, []
        if not recursive:
            return [Fake(self.table, pid) for pid, (ppid, began) in rows.items() if ppid == self.pid and began >= self.create_time()]
        stack, seen = [self.pid], set()
        while stack:
            parent = stack.pop()
            if parent in seen:
                continue
            seen.add(parent)
            for pid, (ppid, began) in rows.items():
                if ppid == parent and began >= self.create_time():     # psutil compares a descendant with the root only
                    found.append(Fake(self.table, pid))
                    stack.append(pid)
        return found


REUSED = {1: (0, 1000.0), 7: (1, 1100.0), 8: (7, 1200.0), 9: (8, 1300.0), 50: (7, 1050.0), 60: (50, 1060.0)}
"""The runner 1 started 7, which started 8 and 9. Pid 7 was an unrelated process's before, and 50, which began at 1050 under that one, is
its orphan: it began after the runner and before the 7 that is now the runner's child, so it is nobody's descendant here."""


def test_a_process_that_began_before_its_parent_is_not_taken_for_its_child(monkeypatch):
    table = Table(REUSED)
    monkeypatch.setattr(testjobs, "psutil", SimpleNamespace(Error=psutil.Error, NoSuchProcess=psutil.NoSuchProcess, Process=table.process))
    assert sorted(found.pid for found in testjobs.tree_below(table.process(1))) == [1, 7, 8, 9]
    assert sorted(found.pid for found in table.process(1).children(recursive=True)) == [7, 8, 9, 50, 60]   # what the walk replaced


def test_ending_a_tree_ends_only_what_was_started_below_it(monkeypatch):
    table = Table(REUSED)
    monkeypatch.setattr(testjobs, "psutil", SimpleNamespace(Error=psutil.Error, NoSuchProcess=psutil.NoSuchProcess, Process=table.process))
    testjobs.end_tree(1, 1000.0)
    assert table.killed == [9, 8, 7, 1]


def test_a_pid_that_is_another_process_now_is_not_ended_nor_is_anything_below_it(monkeypatch):
    table = Table(REUSED)
    monkeypatch.setattr(testjobs, "psutil", SimpleNamespace(Error=psutil.Error, NoSuchProcess=psutil.NoSuchProcess, Process=table.process))
    with pytest.raises(ProcessLookupError):
        testjobs.end_tree(1, 1500.0)
    with pytest.raises(ProcessLookupError):
        testjobs.end_tree(99, 1000.0)
    assert table.killed == []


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
