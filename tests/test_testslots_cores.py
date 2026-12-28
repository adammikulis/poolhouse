"""Admission by processor cores: what a permit's process tree uses is measured, learned and held against the budget.

The processor time of a child marked ``busy-N`` is stated as N cores a second, so what is admitted does not depend on how
loaded the machine running the test is; those children only sleep. One test reads a really busy child."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CORES = SCRIPTS / "testcores.py"

WAITER = r'''
import importlib.util, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
if (Path(sys.argv[1]) / "testcores.py").exists():
    import testcores
    testcores.SETTLED_S = float(sys.argv[3])
spec = importlib.util.spec_from_file_location("testslots", Path(sys.argv[1]) / "testslots.py")
m = importlib.util.module_from_spec(spec); sys.modules["testslots"] = m; spec.loader.exec_module(m)
with m.lease(1, 1, label=sys.argv[2], say=lambda s: None):
    pass
'''


def quiet(_message):
    pass


def stated(process) -> float:
    """N processor seconds a second for a process marked ``busy-N``, none for any other."""
    rate = next((float(word[5:]) for word in process.cmdline() if word.startswith("busy-")), 0.0)
    return rate * (time.time() - process.create_time())


@pytest.fixture
def broker(tmp_path, monkeypatch):
    for name in ("DEV_TEST_REMOTE_LEASE", "DEV_TEST_LEASE", "DEV_TEST_CLASS", "DEV_TEST_ESTIMATE_S", "DEV_TEST_ID", "DEV_TEST_AGENT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (("SLOTS_DIR", str(tmp_path / "slots")), ("BUDGET", "3"), ("OTHER_CORES", "0"),
                        ("MEMORY_AVAILABLE_MB", "64000"), ("WAIT_S", "60")):
        monkeypatch.setenv(f"DEV_TEST_{name}", value)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("testslots", SCRIPTS / "testslots.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "testslots", module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "METER_S", 0.2)
    if CORES.exists():
        import testcores
        real = testcores.seconds
        monkeypatch.setattr(testcores, "seconds",
                            lambda process: real(process) if "really-busy" in process.cmdline() else stated(process))
    return module


@pytest.fixture
def started():
    """Start processes of this test's own, all ended with it."""
    processes = []

    def start(*command, **kwargs):
        processes.append(subprocess.Popen([sys.executable, *command], **kwargs))
        return processes[-1]

    yield start
    for process in processes:
        process.kill()
        process.wait()


def busy(started, cores):
    return started("-c", "import time; time.sleep(120)", f"busy-{cores}")


def waiter(started, label, settled=10.0):
    """Another process asking for a permit; the lease this test holds is not its parent's."""
    return started("-c", WAITER, str(SCRIPTS), label, str(settled),
                   env={name: value for name, value in os.environ.items() if name != "DEV_TEST_LEASE"})


def record(broker, label):
    with broker._mutex(broker.slots_dir()):
        return next((slot.data for slot in broker._read(broker.slots_dir()) if label in slot.data["label"]), {})


def settle(condition, seconds=6.0):
    """Wait until ``condition`` holds or ``seconds`` passed; the assertions after it say which."""
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(.05)


def waits(broker, process, label):
    """Whether the request of ``process`` is queued and stays queued over several admission passes."""
    settle(lambda: record(broker, label) or process.poll() is not None, 30)
    time.sleep(1.0)
    return process.poll() is None and record(broker, label).get("granted") == 0


def test_a_worker_with_busy_children_is_counted_at_what_they_use_and_new_admissions_wait(broker, started):
    with broker.lease(1, 1, label="tests/test_builds.py::test_one", say=quiet):
        busy(started, 3)
        settle(lambda: record(broker, "test_builds").get("cores", 0) >= 2.9)
        light = waiter(started, "tests/test_light.py::test_one")
        assert waits(broker, light, "test_light"), "one permit of three is held, and its tree uses all three cores"
        assert record(broker, "test_builds")["cores"] == pytest.approx(3, abs=0.3)
        status = broker.status()
        assert status["cores"]["tests"] == pytest.approx(3, abs=0.3)
        assert "it needs 1 workers and 0 of 3 are free" in status["first"] and "cores are the tests'" in status["first"]
    assert light.wait(timeout=30) == 0


def test_the_permits_of_one_process_share_what_its_tree_uses(broker, started):
    exported = broker.EXPORT_LEASE.set(False)     # as the admission server holds several: none is the next one's parent
    with broker.lease(1, 1, label="tests/test_one.py::test_one", say=quiet), broker.lease(1, 1, label="tests/test_two.py::test_one", say=quiet):
        busy(started, 2)
        settle(lambda: record(broker, "test_two").get("cores", 0) >= 0.9)
        time.sleep(0.6)
        assert [record(broker, label).get("cores") for label in ("test_one", "test_two")] == [pytest.approx(1, abs=0.3)] * 2
        third = waiter(started, "tests/test_light.py::test_one")
        assert third.wait(timeout=30) == 0, "one permit of three is free: the two held ones use two cores between them"
    broker.EXPORT_LEASE.reset(exported)


def test_the_measured_cost_of_a_test_file_is_what_it_is_admitted_at_next_time(broker, started):
    with broker.lease(1, 1, label="tests/test_builds.py::test_one", say=quiet):
        child = busy(started, 3)
        settle(lambda: record(broker, "test_builds").get("cores", 0) >= 2.9)
        time.sleep(0.6)     # a window wholly inside the lease, which is what is learned
        child.kill()
        child.wait()
    with broker.lease(1, 1, label="tests/test_light.py::test_one", say=quiet):
        again = waiter(started, "tests/test_builds.py::test_two")
        assert waits(broker, again, "test_builds"), "two permits of three are free, but the file was measured at three cores"
    assert again.wait(timeout=30) == 0


def test_a_very_heavy_test_still_runs_alone(broker, started, tmp_path):
    (tmp_path / "slots").mkdir()
    (tmp_path / "slots" / "cores.json").write_text(json.dumps({"tests/test_huge.py": [40000]}))
    with broker.lease(1, 1, label="tests/test_huge.py::test_one", say=quiet) as held:
        assert held.workers == 1
        light = waiter(started, "tests/test_light.py::test_one")
        assert waits(broker, light, "test_light")
    assert light.wait(timeout=30) == 0


def test_a_permit_that_uses_no_processor_stops_holding_back_work(broker, started, monkeypatch):
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    with broker.lease(1, 1, label="tests/test_sleeps.py::test_one", say=quiet):
        if CORES.exists():
            monkeypatch.setattr(sys.modules["testcores"], "SETTLED_S", 0.5)
        light = waiter(started, "tests/test_light.py::test_one", settled=0.5)
        assert light.wait(timeout=30) == 0, "admitted beside a permit that has used nothing"


@pytest.mark.parametrize(("others", "admitted"), [(6, 4), (1000, 2)])
def test_other_programs_take_cores_from_the_budget_and_leave_a_quarter_of_it(broker, monkeypatch, others, admitted):
    monkeypatch.setenv("DEV_TEST_BUDGET", "8")
    monkeypatch.setenv("DEV_TEST_OTHER_CORES", str(others))
    with broker.lease(0, 1, label="tests", say=quiet) as held:
        assert held.workers == admitted


def test_a_busy_process_whose_parent_has_gone_still_counts(broker, started):
    middle = ("import subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', 'busy-2'])\n"
              "print(child.pid, flush=True)\ntime.sleep(1.5)\n")
    with broker.lease(1, 1, label="tests/test_detaches.py::test_one", say=quiet):
        parent = started("-c", middle, stdout=subprocess.PIPE, text=True)
        orphan = int(parent.stdout.readline())
        try:
            parent.wait(timeout=30)
            time.sleep(0.8)
            settle(lambda: record(broker, "test_detaches").get("cores", 0) >= 1.8)
            assert record(broker, "test_detaches").get("cores") == pytest.approx(2, abs=0.3)
        finally:
            with contextlib.suppress(OSError):
                os.kill(orphan, 9)


def test_the_processor_time_of_a_really_busy_child_is_read(broker, started):
    with broker.lease(1, 1, label="tests/test_spins.py::test_one", say=quiet):
        started("-c", "while True: pass", "really-busy")
        settle(lambda: record(broker, "test_spins").get("cores", 0) > 0.05, 30)
        assert record(broker, "test_spins").get("cores", 0) > 0.05


def test_what_other_programs_use_is_what_the_computer_did_less_the_tests(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import testcores

    monkeypatch.delenv("DEV_TEST_OTHER_CORES", raising=False)
    (tmp_path / "host.json").write_text(json.dumps({"at": time.time() - 2, "busy": 100.0, "other": 3.0}))
    monkeypatch.setattr(testcores, "_busy", lambda: 120.0)      # ten cores for the two seconds, four of them the tests'
    testcores.sample_host(tmp_path, 4.0)
    assert testcores.other(tmp_path, machine_wide=True) == pytest.approx((3 + 6) / 2, abs=0.2)
    assert testcores.other(tmp_path, machine_wide=False) == 0


def test_the_status_of_a_run_names_the_cores_it_uses(broker, started, tmp_path):
    import testqueue

    run = testqueue.RunRecord(broker.slots_dir(), "a run of mine", "interactive", 100.0, 4)
    run.update(state=testqueue.RUNNING, granted=1, started=time.time())
    try:
        with broker.lease(1, 1, label="tests/test_builds.py::test_one", say=quiet):
            busy(started, 2)
            settle(lambda: record(broker, "test_builds").get("cores", 0) >= 1.8)
            found = broker.status()
            assert found["runs"][0].get("cores") == pytest.approx(2, abs=0.3)
            said = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import testrun; "
                                   "sys.exit(testrun.main(['status']))", str(SCRIPTS)],
                                  capture_output=True, text=True, timeout=90, cwd=ROOT).stdout
            assert "cores: the tests' processes use" in said and "a run of mine" in said.split("cores:", 1)[1], said
    finally:
        run.close()
