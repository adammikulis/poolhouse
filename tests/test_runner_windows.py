"""The test runner runs where there is no fcntl, no process group and no Unix socket: native Windows."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import envcheck  # noqa: E402
import testkind  # noqa: E402
import testqueue  # noqa: E402
import testreuse_run as run  # noqa: E402
import testreuse_store as storage  # noqa: E402
import testslots  # noqa: E402
from node_kit import WorkspaceNode  # noqa: E402

from poolhouse import files  # noqa: E402

POSIX_ONLY = {"fcntl", "pty", "termios", "resource", "pwd", "grp"}
"""Standard-library modules that exist on POSIX and not on Windows: importing one at module level ends a run there before its first test."""


def loaded_before_a_test_runs() -> set[Path]:
    """The scripts and test kits the runner and the conftest import at module level (what ``src`` holds is not walked)."""
    todo, seen = [ROOT / "scripts" / "testrun.py", ROOT / "tests" / "conftest.py", ROOT / "tests" / "node_kit.py"], set()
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
    table = testkind.Jobs("project", tmp_path) if held == "jobs" else storage.Store(tmp_path)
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


def test_the_signals_that_end_a_run_are_the_ones_this_platform_has():
    assert signal.SIGTERM in testkind.STOP_SIGNALS
    assert all(isinstance(number, signal.Signals) for number in testkind.STOP_SIGNALS)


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
    testslots._write_allocation(tmp_path, SimpleNamespace(cap=4, used=1, waiting=[], free=lambda: 2))
    with files.reading(tmp_path / testslots.ALLOCATION) as reader:
        testslots._write_allocation(tmp_path, SimpleNamespace(cap=5, used=2, waiting=[], free=lambda: 2))
        assert json.load(reader)["cap"] == 4
    assert testslots._load(tmp_path / testslots.ALLOCATION)["cap"] == 5


def test_writing_the_pass_record_closes_no_descriptor_a_lock_may_hold_the_number_of(tmp_path, monkeypatch):
    """A temporary file made with `mkstemp` and closed with `os.close` can be handed the number of a lock descriptor closed just before,
    and a test that counts the closes of each lock descriptor sees it twice (tests/test_testslots_holds.py)."""
    closed = []
    real = os.close
    monkeypatch.setattr(os, "close", lambda descriptor: (closed.append(descriptor), real(descriptor))[1])
    testslots._write_allocation(tmp_path, SimpleNamespace(cap=4, used=1, waiting=[], free=lambda: 2))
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
