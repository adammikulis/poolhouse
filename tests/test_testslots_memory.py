"""Test admission by memory: a permit waits when the machine's measured memory is spoken for, says why, learns what work used, and
a lone job always runs; a dead holder's processes are ended by the start time they were seen with, not by name."""

# ruff: noqa: F811
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_testslots_storm import broker  # noqa: F401  (fixture)

from poolhouse.hub import memory
from tests.kit.waiting import wait_until

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import testmemory  # noqa: E402

MIB = 1024**2


def quiet(_message):
    return None


@pytest.fixture
def small_machine(broker, tmp_path, monkeypatch):
    """A broker with 1500 MiB left and 500 MiB reserved, in which a worker of ``tests/x.py`` is known to use 600 MiB."""
    monkeypatch.setenv("DEV_TEST_MEMORY_AVAILABLE_MB", "1500")
    monkeypatch.setenv("DEV_TEST_MEMORY_RESERVE_MB", "500")
    monkeypatch.setenv("DEV_TEST_BUDGET", "8")
    (tmp_path / "slots" / testmemory.HISTORY).write_text(json.dumps({"tests/x.py": [600 * MIB]}))
    return broker


def test_a_second_permit_waits_for_memory_while_cores_are_free_and_says_why(small_machine, tmp_path):
    broker, said = small_machine, []
    first_in, release, second_in = threading.Event(), threading.Event(), threading.Event()
    # The first permit is for a small child's work: what the meter measures of it comes off what it is still expected to grow by, and the
    # machine's memory left is a fixed figure here, so measuring this pytest process would free room as it happens to be large.
    work = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])

    def first():
        broker.EXPORT_LEASE.set(False)
        with broker.held_by(work.pid), broker.lease(1, 1, label="tests/x.py::one", say=quiet):
            first_in.set()
            release.wait(30)

    def second():
        broker.EXPORT_LEASE.set(False)
        with broker.lease(1, 1, label="tests/x.py::two", say=said.append):
            second_in.set()

    holder = threading.Thread(target=first)
    holder.start()
    assert first_in.wait(30)
    waiter = threading.Thread(target=second)
    waiter.start()
    try:
        time.sleep(1.5)
        # On a loaded machine the waiter's thread may not have made its admission pass by now: wait for the pass that records it.
        allocation = wait_until(lambda: (found := json.loads((tmp_path / "slots" / broker.ALLOCATION).read_text()))["why"] and found,
                                what="an admission pass records the second permit as waiting")
        assert not second_in.is_set(), "the second permit was granted although 600 MiB of the 1000 MiB room is spoken for"
        why = next(iter(allocation["why"].values()))
        assert why.startswith("memory: it needs 600 MiB (measured)") and "reserve" in why, why
        assert allocation["used"] == 1 and allocation["cap"] == 8
    finally:
        release.set()
        holder.join(30)
        waiter.join(30)
        work.kill()
        work.wait(timeout=10)
    assert second_in.is_set()


def test_a_lone_job_runs_on_a_machine_with_no_memory_left(broker, monkeypatch):
    monkeypatch.setenv("DEV_TEST_MEMORY_AVAILABLE_MB", "10")
    monkeypatch.setenv("DEV_TEST_MEMORY_RESERVE_MB", "4000")
    broker.EXPORT_LEASE.set(False)
    with broker.lease(4, 1, label="tests/y.py::t", say=quiet) as got:
        assert got.workers == 1


def test_the_workers_a_request_gets_are_those_its_memory_holds(small_machine):
    broker = small_machine
    broker.EXPORT_LEASE.set(False)
    with broker.lease(0, 1, label="tests/x.py::auto", say=quiet) as got:
        assert got.workers == 1               # 1000 MiB of room holds one worker of 600 MiB
    (small_machine.slots_dir() / testmemory.HISTORY).write_text(json.dumps({"tests/x.py": [100 * MIB]}))
    with broker.lease(0, 1, label="tests/x.py::auto", say=quiet) as got:
        assert got.workers == 8               # ten fit, the budget is eight


def test_the_peak_of_a_holder_is_measured_and_becomes_the_expectation(broker, tmp_path, monkeypatch):
    broker.EXPORT_LEASE.set(False)
    child = subprocess.Popen([sys.executable, "-c", "import time; b = bytearray(160 * 1024 * 1024); b[::4096] = b'x' * len(b[::4096]); time.sleep(30)"])
    try:
        with broker.lease(1, 1, label="tests/learned.py::t", say=quiet):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                broker.METER.sample([next((tmp_path / "slots").glob("*.slot"))])
                record = json.loads(next((tmp_path / "slots").glob("*.slot")).read_text())
                if record["peak"] >= 160 * MIB:
                    break
                time.sleep(.2)
            assert record["peak"] >= 160 * MIB and any(row[0] == child.pid for row in record["tree"])
    finally:
        child.kill()
        child.wait(timeout=10)
    learned = testmemory.load(tmp_path / "slots")["tests/learned.py"]
    assert learned and learned[-1] >= 160 * MIB


def test_an_unmeasured_test_file_is_expected_like_the_ninetieth_percentile_of_measured_ones_and_a_measured_one_like_its_peak():
    history = {f"tests/f{i}.py": [i * MIB] for i in range(1, 11)}
    assert testmemory.expected(history, testmemory.WORK, "tests/new.py") == (9 * MIB, False)
    assert testmemory.expected({"tests/a.py": [1, 5, 3]}, testmemory.WORK, "tests/a.py") == (5, True)
    assert testmemory.expected({}, testmemory.BUILD, "node build") == (testmemory.UNMEASURED[testmemory.BUILD], False)


def test_a_record_whose_holder_died_has_the_processes_it_was_seen_with_ended_and_a_reused_number_is_left_alone(broker, tmp_path):
    seen = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    reused = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    import psutil
    try:
        started = psutil.Process(seen.pid).create_time()
        dead = tmp_path / "slots" / "1-dead.slot"
        dead.write_text(json.dumps({"label": "x", "pid": 1, "want": 1, "minimum": 1, "granted": 1, "token": "t",
                                    "tree": [[seen.pid, started], [reused.pid, started - 3600]]}))
        assert broker._read(tmp_path / "slots") == []
        assert seen.wait(timeout=20) is not None
        assert reused.poll() is None and not dead.exists()
    finally:
        for process in (seen, reused):
            process.kill()
            process.wait(timeout=10)


def test_the_status_names_the_memory_left_and_each_running_permits_use(small_machine, capsys):
    broker = small_machine
    broker.EXPORT_LEASE.set(False)
    with broker.lease(1, 1, label="tests/x.py::t", say=quiet):
        assert broker.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "memory: 1.5 GiB DEV_TEST_MEMORY_AVAILABLE_MB, 500 MiB reserved" in out


def test_the_machine_wide_budget_is_the_cores_less_two_and_a_larger_setting_does_not_raise_it(broker, monkeypatch, tmp_path):
    monkeypatch.delenv("DEV_TEST_BUDGET", raising=False)
    monkeypatch.delenv("DEV_TEST_RESERVED_CORES", raising=False)
    assert broker.base_budget(16) == 14
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / ".cache" / "dev-test-slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "500")
    assert broker.budget() == broker.base_budget()


def test_headroom_is_the_smaller_of_physical_and_commit_on_windows_and_halves_under_pressure_on_a_mac(monkeypatch):
    monkeypatch.setattr(memory, "_windows_memory", lambda: (64, 27, 7))
    assert memory.headroom() == (7, "commit headroom")
    monkeypatch.setattr(memory, "_windows_memory", lambda: (64, 27, 40))
    assert memory.headroom() == (27, "available physical memory")
    monkeypatch.setattr(memory, "_windows_memory", lambda: None)
    monkeypatch.setattr(memory, "free_memory", lambda: 100)
    monkeypatch.setattr(memory.sys, "platform", "darwin")
    monkeypatch.setattr(memory, "_macos_pressure", lambda: 2)
    assert memory.headroom() == (50, "memory pressure")
    monkeypatch.setattr(memory, "_macos_pressure", lambda: 4)
    assert memory.headroom() == (0, "memory pressure")
    monkeypatch.setattr(memory.sys, "platform", "linux")
    assert memory.headroom() == (100, "available memory")


def test_the_node_build_gives_cargo_the_jobs_it_was_admitted_for(tmp_path, monkeypatch):
    import testnode
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs["env"])
        return subprocess.CompletedProcess(argv, 1, "", "no")

    monkeypatch.setattr(testnode.testprocess, "run", run)
    with pytest.raises(testnode.BuildError):
        testnode.compile_node(tmp_path, tmp_path / "t", "cargo", 3)
    assert seen["CARGO_BUILD_JOBS"] == "3"


class Table:
    """A process table standing in for psutil's: ``pid: (start time, program name, command line)``."""

    def __init__(self, rows):
        self.rows = rows

    def __call__(self, pid):
        started, name, argv = self.rows[pid]
        return SimpleNamespace(pid=pid, create_time=lambda: started, name=lambda: name, cmdline=lambda: argv,
                               memory_info=lambda: SimpleNamespace(rss=1, private=1))


def test_a_child_older_than_its_parent_belongs_to_an_earlier_owner_of_that_number(monkeypatch):
    table = Table({100: (50.0, "python.exe", []), 101: (60.0, "cl.exe", []), 102: (70.0, "link.exe", []),
                   200: (10.0, "editor.exe", []), 201: (65.0, "worker.exe", [])})
    monkeypatch.setattr(testmemory.psutil, "Process", table)
    used, tree = testmemory.measure(100, set(), {100: [101, 200], 101: [102, 201], 102: [200]})
    assert sorted(pid for pid, _ in tree) == [100, 101, 102, 201] and used == 4


def test_shared_helpers_and_what_they_start_are_neither_measured_nor_ended(monkeypatch):
    table = Table({100: (50.0, "python.exe", ["python", "-m", "poolhouse.cli", "test"]),
                   101: (60.0, "python.exe", ["python", "-m", "pytest"]),
                   102: (60.0, "mspdbsrv.exe", []), 103: (60.0, "sccache", []),
                   104: (60.0, "poolhouse-node.exe", []),
                   105: (60.0, "python.exe", ["python", "-m", "poolhouse.daemon"]),
                   106: (60.0, "java.exe", ["java", "org.gradle.launcher.daemon.bootstrap.GradleDaemon"]),
                   107: (70.0, "worker.exe", [])})
    monkeypatch.setattr(testmemory.psutil, "Process", table)
    used, tree = testmemory.measure(100, set(), {100: [101, 102, 103, 104, 105, 106], 105: [107]})
    assert sorted(pid for pid, _ in tree) == [100, 101] and used == 2

    ended = []
    monkeypatch.setattr(testmemory.procscan, "alive", lambda pid, started: True)
    monkeypatch.setattr(testmemory.procscan, "end", lambda processes, grace_s: ended.extend(processes) or processes)
    assert testmemory.reap([[pid, row[0]] for pid, row in table.rows.items() if pid != 107]) == [100, 101]
