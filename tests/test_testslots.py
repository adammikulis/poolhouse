"""scripts/testslots.py: a shared worker budget that makes test runs queue instead of piling up."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.kit.load_helpers import load_script

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "testslots.py"

CHILD = r'''
import importlib.util, json, sys, time
from pathlib import Path
spec = importlib.util.spec_from_file_location("testslots", sys.argv[1]); m = importlib.util.module_from_spec(spec); sys.modules["testslots"] = m; spec.loader.exec_module(m)
log, want, hold, label = sys.argv[2], int(sys.argv[3]), float(sys.argv[4]), sys.argv[5]
with m.lease(want, min(2, want), label=label, say=lambda s: None) as g:
    t0 = time.time()
    if sys.argv[6]:
        deadline = time.monotonic() + 30
        while not Path(sys.argv[6]).exists():
            assert time.monotonic() < deadline
            time.sleep(.01)
    else:
        time.sleep(hold)
    with open(log, "w") as f:
        f.write(json.dumps({"label": label, "workers": g.workers, "start": t0, "end": time.time()}) + "\n")
'''


def _env(tmp_path, budget):
    inherited = {name: value for name, value in os.environ.items() if name not in {"DEV_TEST_REMOTE_LEASE", "DEV_TEST_LEASE"}}
    return {**inherited, "DEV_TEST_SLOTS_DIR": str(tmp_path / "slots"), "DEV_TEST_BUDGET": str(budget), "DEV_TEST_WAIT_S": "60"}


def _spawn(tmp_path, budget, want, hold, label):
    records = tmp_path / "records"
    records.mkdir(exist_ok=True)
    release = hold if isinstance(hold, Path) else None
    seconds = 0 if release else hold
    return subprocess.Popen([sys.executable, "-c", CHILD, str(SCRIPT), str(records / f"{label}.json"),
                             str(want), str(seconds), label, str(release) if release else ""],
                            env=_env(tmp_path, budget))


def _records(tmp_path):
    return sorted((json.loads(path.read_text()) for path in (tmp_path / "records").glob("*.json")),
                  key=lambda record: record["start"])


def _wait_for_slot(tmp_path, process, label, granted):
    module = load_script(SCRIPT, "testslots")
    (tmp_path / "slots").mkdir(exist_ok=True)
    deadline = time.monotonic() + 20
    while True:
        assert process.poll() is None
        with module._mutex(tmp_path / "slots"):
            if any(slot.data["label"] == label and slot.granted == granted
                   for slot in module._read(tmp_path / "slots")):
                return
        assert time.monotonic() < deadline, label
        time.sleep(.01)


def test_concurrent_grants_never_exceed_the_budget_and_all_runs_finish(tmp_path):
    budget = 8
    procs = []
    for i in range(6):
        procs.append(_spawn(tmp_path, budget, 4, 0.8, f"run{i}"))
        time.sleep(0.05)
    assert all(p.wait(timeout=60) == 0 for p in procs)
    recs = _records(tmp_path)
    assert len(recs) == 6
    for r in recs:                                           # at every run's start, the workers of all live runs fit
        live = sum(o["workers"] for o in recs if o["start"] <= r["start"] < o["end"])
        assert live <= budget, (live, recs)
    assert max(r["end"] for r in recs) - min(r["start"] for r in recs) > 1.4     # they really queued (6x4 workers > 8)


def test_runs_are_granted_in_arrival_order(tmp_path):
    release = tmp_path / "release"
    processes = []
    try:
        first = _spawn(tmp_path, 4, 4, release, "first")
        processes.append(first)
        _wait_for_slot(tmp_path, first, "first", 4)
        second = _spawn(tmp_path, 4, 4, 0.3, "second")
        processes.append(second)
        _wait_for_slot(tmp_path, second, "second", 0)
        third = _spawn(tmp_path, 4, 4, 0.3, "third")
        processes.append(third)
        _wait_for_slot(tmp_path, third, "third", 0)
        release.touch()
        assert all(process.wait(timeout=60) == 0 for process in processes)
        assert [record["label"] for record in _records(tmp_path)] == ["first", "second", "third"]
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def test_a_killed_holder_frees_its_workers(tmp_path):
    holder = _spawn(tmp_path, 4, 4, tmp_path / "never", "doomed")
    _wait_for_slot(tmp_path, holder, "doomed", 4)
    waiter = _spawn(tmp_path, 4, 4, 0.1, "waiter")
    _wait_for_slot(tmp_path, waiter, "waiter", 0)
    assert waiter.poll() is None                              # still waiting behind the live holder
    holder.kill()
    assert waiter.wait(timeout=30) == 0
    assert [r["label"] for r in _records(tmp_path)] == ["waiter"]


def test_status_lists_running_and_waiting(tmp_path):
    release = tmp_path / "release"
    holder = _spawn(tmp_path, 4, 4, release, "holder")
    _wait_for_slot(tmp_path, holder, "holder", 4)
    waiter = _spawn(tmp_path, 4, 4, 0.1, "waiter")
    _wait_for_slot(tmp_path, waiter, "waiter", 0)
    out = subprocess.run([sys.executable, str(SCRIPT), "status"], env=_env(tmp_path, 4), capture_output=True, text=True, timeout=30).stdout
    release.touch()
    assert "running" in out and "holder" in out and "waiting" in out and "waiter" in out
    for p in (holder, waiter):
        assert p.wait(timeout=60) == 0


def test_a_run_gets_fewer_workers_when_the_budget_is_partly_used_but_never_below_its_minimum(tmp_path):
    release = tmp_path / "release"
    a = _spawn(tmp_path, 6, 4, release, "a")
    _wait_for_slot(tmp_path, a, "a", 4)
    b = _spawn(tmp_path, 6, 4, 0.2, "b")                       # 2 free: runs now with 2 (its minimum is min(2, 4))
    assert b.wait(timeout=30) == 0
    release.touch()
    assert a.wait(timeout=30) == 0
    got = {r["label"]: r["workers"] for r in _records(tmp_path)}
    assert got == {"a": 4, "b": 2}


def test_disabled_environment_cannot_bypass_the_budget(tmp_path):
    environment = {**_env(tmp_path, 1), "DEV_TEST_SLOTS": "off"}
    result = subprocess.run([sys.executable, str(SCRIPT), "run", "--want", "7", "--min", "1", "--",
                             sys.executable, "-c", "import os; print(os.environ['DEV_TEST_WORKERS'])"],
                            env=environment, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0
    assert result.stdout.strip() == "1"


def test_the_run_command_queues_and_hands_the_granted_workers_to_the_command(tmp_path):
    out = subprocess.run([sys.executable, str(SCRIPT), "run", "--want", "3", "--min", "2", "--label", "t", "--",
                          sys.executable, "-c", "import os; print(os.environ['DEV_TEST_WORKERS'])"],
                         env=_env(tmp_path, 8), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "3"
    bad = subprocess.run([sys.executable, str(SCRIPT), "run", "--want", "1", "--", sys.executable, "-c", "raise SystemExit(7)"],
                         env=_env(tmp_path, 8), capture_output=True, text=True, timeout=60)
    assert bad.returncode == 7                                   # the command's exit status is passed through


def test_the_budget_is_the_base_whatever_the_load(monkeypatch):
    monkeypatch.setenv("DEV_TEST_RESERVED_CORES", "1")
    monkeypatch.delenv("DEV_TEST_BUDGET", raising=False)
    m = load_script(SCRIPT, "testslots")
    monkeypatch.setattr(m, "_cores", lambda: 16)
    for load in (0.1, 31.9, 32.1, 165.0, 500.0):
        monkeypatch.setattr(m.os, "getloadavg", lambda load=load: (load, load, load))
        assert m.budget() == 15
    assert m.base_budget(1) == 1


def test_a_pinned_budget_ignores_the_load(monkeypatch):
    m = load_script(SCRIPT, "testslots")
    monkeypatch.setenv("DEV_TEST_BUDGET", "5")
    assert m.budget() == 5


HEAVY_CHILD = r'''
import importlib.util, json, sys, time
spec = importlib.util.spec_from_file_location("testslots", sys.argv[1]); m = importlib.util.module_from_spec(spec); sys.modules["testslots"] = m; spec.loader.exec_module(m)
log = sys.argv[2]
with m.heavy_lane("t", say=lambda s: None):
    if len(sys.argv) > 4:
        open(sys.argv[4], "w").close()                       # the lane is held: the test may go on
    t0 = time.time(); time.sleep(float(sys.argv[3]))
    with open(log, "w") as f:
        f.write(json.dumps({"start": t0, "end": time.time()}) + "\n")
'''


def test_heavy_lanes_limit_concurrent_heavy_work_across_processes(tmp_path):
    env = {**_env(tmp_path, 8), "DEV_TEST_HEAVY_LANES": "2"}
    procs = [subprocess.Popen([sys.executable, "-c", HEAVY_CHILD, str(SCRIPT), str(tmp_path / f"lane-{index}.json"), "0.6"],
                              env=env) for index in range(6)]
    assert all(p.wait(timeout=60) == 0 for p in procs)
    recs = [json.loads(path.read_text()) for path in tmp_path.glob("lane-*.json")]
    assert len(recs) == 6
    for r in recs:
        assert sum(1 for o in recs if o["start"] <= r["start"] + 1e-3 < o["end"]) <= 2, recs


def test_a_killed_heavy_test_frees_its_lane(tmp_path):
    env = {**_env(tmp_path, 8), "DEV_TEST_HEAVY_LANES": "1"}
    holder = subprocess.Popen([sys.executable, "-c", HEAVY_CHILD, str(SCRIPT), str(tmp_path / "lanes.jsonl"), "60", str(tmp_path / "held")],
                              env=env)
    deadline = time.monotonic() + 30
    while not (tmp_path / "held").exists():
        assert holder.poll() is None and time.monotonic() < deadline
        time.sleep(0.01)
    waiter = subprocess.Popen([sys.executable, "-c", HEAVY_CHILD, str(SCRIPT), str(tmp_path / "lanes.jsonl"), "0.1"],
                              env=env)
    assert waiter.poll() is None
    holder.kill()
    assert waiter.wait(timeout=30) == 0
    holder.wait(timeout=10)


def _grants(tmp_path):
    return {r["label"]: r["workers"] for r in _records(tmp_path)}


def test_an_auto_run_on_an_idle_machine_gets_the_whole_budget(tmp_path):
    """`want=0` is auto: a lone run is not capped by a default; the load-aware budget is the only limit."""
    assert _spawn(tmp_path, 12, 0, 0.1, "alone").wait(timeout=60) == 0
    assert _grants(tmp_path) == {"alone": 12}


def test_an_auto_run_takes_only_what_a_busy_machine_can_spare(tmp_path):
    release = tmp_path / "release"
    holder = _spawn(tmp_path, 14, 8, release, "holder")
    _wait_for_slot(tmp_path, holder, "holder", 8)
    auto = _spawn(tmp_path, 14, 0, 0.1, "auto")
    assert auto.wait(timeout=60) == 0
    release.touch()
    assert holder.wait(timeout=60) == 0
    got = _grants(tmp_path)
    assert got["holder"] == 8 and got["auto"] == 6, got      # 14 - 8 in use: neither the whole budget nor a fixed default


def test_a_fixed_want_is_still_a_ceiling_not_a_target(tmp_path):
    assert _spawn(tmp_path, 12, 4, 0.1, "fixed").wait(timeout=60) == 0
    assert _grants(tmp_path) == {"fixed": 4}


def test_the_first_queued_auto_run_takes_every_free_worker_and_the_next_waits_its_turn(tmp_path):
    release = tmp_path / "release"
    blocker = _spawn(tmp_path, 10, 10, release, "blocker")
    _wait_for_slot(tmp_path, blocker, "blocker", 10)
    a = _spawn(tmp_path, 10, 0, 0.4, "a")
    _wait_for_slot(tmp_path, a, "a", 0)
    b = _spawn(tmp_path, 10, 0, 0.4, "b")
    _wait_for_slot(tmp_path, b, "b", 0)
    release.touch()
    assert all(p.wait(timeout=60) == 0 for p in (blocker, a, b))
    got = _grants(tmp_path)
    assert got["a"] == 10 and got["b"] == 10, got             # no run is held to half the budget while another waits
    records = {r["label"]: r for r in _records(tmp_path)}
    assert records["b"]["start"] >= records["a"]["end"] - 0.05, records


def test_nested_live_lease_is_refused_instead_of_queued(tmp_path, monkeypatch):
    module = load_script(SCRIPT, "testslots")
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    with module.lease(1, 1, say=lambda message: None):
        result = subprocess.run([sys.executable, str(SCRIPT), "run", "--want", "1", "--", sys.executable, "-c", "pass"],
                                capture_output=True, text=True, timeout=5)
    assert result.returncode != 0
    assert "nested CPU run" in result.stderr


def test_a_minimum_cannot_override_the_budget(tmp_path, monkeypatch):
    import pytest
    module = load_script(SCRIPT, "testslots")
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    with pytest.raises(ValueError, match=r"needs at least 2 workers and the worker budget is 1 \(DEV_TEST_BUDGET when set"), module.lease(2, 2):
        pass


def test_a_wait_past_the_limit_names_the_limit_its_value_and_the_variable(tmp_path):
    release = tmp_path / "release"
    holder = _spawn(tmp_path, 1, 1, release, "holder")
    try:
        _wait_for_slot(tmp_path, holder, "holder", 1)
        (tmp_path / "records").mkdir(exist_ok=True)
        late = subprocess.run([sys.executable, "-c", CHILD, str(SCRIPT), str(tmp_path / "records" / "late.json"), "1", "0", "late", ""],
                              env={**_env(tmp_path, 1), "DEV_TEST_WAIT_S": "1"}, capture_output=True, text=True, timeout=60)
    finally:
        release.touch()
        holder.wait(timeout=60)
    assert late.returncode != 0
    assert "the wait limit is 1 s (DEV_TEST_WAIT_S, default 3600)" in late.stderr, late.stderr


ELASTIC_TEST = '''
import json, os, time
from pathlib import Path
import pytest

@pytest.fixture(autouse=True)
def record(request):
    start = time.time()
    time.sleep(.05)
    yield
    time.sleep(.05)
    with Path(os.environ["TEST_LOG"]).open("a") as stream:
        stream.write(json.dumps({"name": request.node.name, "start": start, "end": time.time()}) + "\\n")

def test_tail():
    ready = Path(os.environ["TAIL_READY"])
    ready.touch()
    deadline = time.monotonic() + 20
    while not ready.with_name("tail-release").exists():
        assert time.monotonic() < deadline
        time.sleep(.01)

def test_fast_a():
    time.sleep(.1)

def test_fast_b():
    time.sleep(.1)
'''


def _elastic(tmp_path, test_file, workers):
    environment = {**_env(tmp_path, 2), "PYTHONPATH": str(ROOT / "scripts"),
                   "TEST_LOG": str(tmp_path / "elastic.jsonl"), "TAIL_READY": str(tmp_path / "tail-ready")}
    command = [sys.executable, str(SCRIPT), "pytest", "--want", str(workers), "--", sys.executable,
               "-m", "pytest", "-q", "-n", "{workers}", "-p", "testslots_pytest", str(test_file)]
    return subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_idle_tail_workers_release_capacity_for_another_suite(tmp_path):
    first_file = tmp_path / "test_first.py"
    first_file.write_text(ELASTIC_TEST)
    second_file = tmp_path / "test_second.py"
    second_file.write_text(ELASTIC_TEST.replace("def test_tail():", "def unused_tail():"))
    release = tmp_path / "tail-release"
    processes = []
    try:
        first = _elastic(tmp_path, first_file, 2)
        processes.append(first)
        deadline = time.monotonic() + 20
        while not (tmp_path / "tail-ready").exists():
            assert first.poll() is None, first.communicate()
            assert time.monotonic() < deadline
            time.sleep(.05)
        second = _elastic(tmp_path, second_file, 1)
        processes.append(second)
        second_output = second.communicate(timeout=20)
        assert second.returncode == 0, second_output
        assert first.poll() is None, "The second suite must finish while the long tail remains active"
        release.touch()
        first_output = first.communicate(timeout=20)
        assert first.returncode == 0, first_output
        records = [json.loads(line) for line in (tmp_path / "elastic.jsonl").read_text().splitlines()]
        assert len(records) == 5
        for record in records:
            assert sum(other["start"] <= record["start"] < other["end"] for other in records) <= 2, records
    finally:
        release.touch()
        for process in processes:
            try:
                process.communicate(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)


def test_remote_nested_command_is_refused_without_deadlocking(tmp_path):
    test_file = tmp_path / "test_nested.py"
    test_file.write_text(f'''import subprocess, sys

def test_nested():
    result = subprocess.run([sys.executable, {str(SCRIPT)!r}, "run", "--want", "1", "--", sys.executable, "-c", "pass"],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode != 0
    assert "nested CPU run" in result.stderr
''')
    process = _elastic(tmp_path, test_file, 1)
    output = process.communicate(timeout=20)
    assert process.returncode == 0, output


def _rpc_module():
    sys.path.insert(0, str(ROOT / "scripts"))
    import testslots_rpc
    return testslots_rpc


def _rpc_socket(server, token):
    import socket
    connection = socket.create_connection(server.server_address, timeout=5)
    stream = connection.makefile("rwb")
    stream.write(json.dumps({"token": token, "operation": "acquire", "label": "rpc proof", "parent": None,
                                  "phase": "test", "heavy": False, "pid": os.getpid()}).encode() + b"\n")
    stream.flush()
    return connection, stream


def test_invalid_rpc_token_cannot_acquire_capacity(tmp_path, monkeypatch):
    rpc = _rpc_module()
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    server = rpc.Admission()
    try:
        server.admitted.set()
        server.collected.set()
        connection, stream = _rpc_socket(server, "0" * 48)
        with connection, stream:
            assert "invalid admission token" in json.loads(stream.readline())["error"]
        assert rpc.testslots.status()["in_use"] == 0
    finally:
        server.finish()


def test_disconnected_rpc_waiter_releases_its_queue_entry(tmp_path, monkeypatch):
    rpc = _rpc_module()
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    server = rpc.Admission()
    holder = waiter = None
    holder_stream = waiter_stream = None
    try:
        server.admitted.set()
        server.collected.set()
        holder, holder_stream = _rpc_socket(server, server.token)
        assert "lease" in json.loads(holder_stream.readline())
        waiter, waiter_stream = _rpc_socket(server, server.token)
        deadline = time.monotonic() + 5
        while not rpc.testslots.status()["waiting"]:
            assert time.monotonic() < deadline
            time.sleep(.01)
        waiter_stream.close()
        waiter.close()
        while rpc.testslots.status()["waiting"]:
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert rpc.testslots.status()["in_use"] == 1
    finally:
        for resource in (waiter_stream, waiter, holder_stream, holder):
            if resource is not None:
                resource.close()
        server.finish()


def test_short_tests_do_not_wait_for_a_polling_tail_between_batches(tmp_path):
    test_file = tmp_path / "test_short.py"
    test_file.write_text('''import json, os, time
from pathlib import Path
import pytest

@pytest.mark.parametrize("case", range(80))
def test_short(case):
    start = time.time()
    time.sleep(.005)
    with Path(os.environ["TEST_LOG"]).open("a") as stream:
        stream.write(json.dumps({"start": start, "end": time.time()}) + "\\n")
''')
    process = _elastic(tmp_path, test_file, 2)
    output = process.communicate(timeout=30)
    assert process.returncode == 0, output
    assert "testslots: waiting" not in output[1], output[1]
    records = [json.loads(line) for line in (tmp_path / "elastic.jsonl").read_text().splitlines()]
    assert len(records) == 80
    duration = max(record["end"] for record in records) - min(record["start"] for record in records)
    # The same file on the same two workers with no slots at all: what this machine's pytest costs per test, which a slot must not add a polling
    # tail to. 3 s where the machine is fast (the bound this test always had), the plain time and half again on a slower one (the macOS runner).
    plain_run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", "2", "-p", "no:cacheprovider", str(test_file)], capture_output=True,
                               text=True, timeout=60, env={**os.environ, "TEST_LOG": str(tmp_path / "plain.jsonl")}, check=False)
    assert plain_run.returncode == 0, plain_run.stdout + plain_run.stderr
    plain = [json.loads(line) for line in (tmp_path / "plain.jsonl").read_text().splitlines()]
    baseline = max(record["end"] for record in plain) - min(record["start"] for record in plain)
    measurement = {"tests": 80, "workers": 2, "duration_seconds": duration, "plain_seconds": baseline}
    print(json.dumps(measurement))
    assert duration < max(3, 1.5 * baseline + 0.5), measurement
    for record in records:
        assert sum(other["start"] <= record["start"] < other["end"] for other in records) <= 2


def test_backfill_uses_idle_capacity_while_the_head_is_young_and_stops_after_two_requests_have_passed_it(tmp_path):
    release = tmp_path / "release"
    processes = []
    try:
        holder = _spawn(tmp_path, 3, 2, release, "holder")
        processes.append(holder)
        _wait_for_slot(tmp_path, holder, "holder", 2)
        older = _spawn(tmp_path, 3, 2, .1, "older")
        processes.append(older)
        _wait_for_slot(tmp_path, older, "older", 0)
        for label in ("first", "second"):
            process = _spawn(tmp_path, 3, 1, .1, label)
            processes.append(process)
            assert process.wait(timeout=10) == 0
        third = _spawn(tmp_path, 3, 1, .1, "third")
        processes.append(third)
        _wait_for_slot(tmp_path, third, "third", 0)
        assert third.poll() is None
        release.touch()
        assert all(process.wait(timeout=10) == 0 for process in (holder, older, third))
        records = {record["label"]: record for record in _records(tmp_path)}
        assert all(records[label]["start"] < records["holder"]["end"] for label in ("first", "second"))
        assert records["third"]["start"] >= records["holder"]["end"] and records["older"]["start"] >= records["holder"]["end"]
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def test_reserved_capacity_is_configurable_and_a_budget_setting_cannot_raise_the_machine_wide_one(monkeypatch, tmp_path):
    module = load_script(SCRIPT, "testslots")
    monkeypatch.setenv("DEV_TEST_RESERVED_CORES", "4")
    assert module.base_budget(16) == 12
    monkeypatch.setenv("DEV_TEST_BUDGET", "22")
    monkeypatch.setattr(module, "_cores", lambda: 16)
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "own"))
    assert module.budget() == 22
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(Path.home() / ".cache" / "dev-test-slots"))
    assert module.budget() == 12


def test_worker_configuration_is_admitted_across_concurrent_suites(tmp_path):
    configuration = '''import json, os, time
from pathlib import Path
start = time.time()
time.sleep(.15)
with Path(os.environ["TEST_LOG"]).open("a") as stream:
    stream.write(json.dumps({"start": start, "end": time.time()}) + "\\n")
'''
    files = []
    for name in ("first", "second"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "conftest.py").write_text(configuration)
        test_file = directory / "test_work.py"
        test_file.write_text("def test_work():\n    pass\n")
        files.append(test_file)
    processes = [_elastic(tmp_path, test_file, 2) for test_file in files]
    for process in processes:
        output = process.communicate(timeout=30)
        assert process.returncode == 0, output
    records = [json.loads(line) for line in (tmp_path / "elastic.jsonl").read_text().splitlines()]
    assert len(records) == 6
    for record in records:
        assert sum(other["start"] <= record["start"] < other["end"] for other in records) <= 2, records


def test_live_incomplete_records_do_not_crash_admission(tmp_path):
    from poolhouse.lock import take

    directory = tmp_path / 'slots'
    directory.mkdir()
    descriptors = []
    try:
        for index, document in enumerate(('{}', '[]', '{"minimum":', '{"pid":true,"minimum":1}')):
            path = directory / f'0-{index}.slot'
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            descriptors.append(descriptor)
            assert take(descriptor)
            path.write_text(document)
        processes = [_spawn(tmp_path, 2, 1, .02, f'valid-{index}') for index in range(12)]
        assert all(process.wait(timeout=10) == 0 for process in processes)
        records = _records(tmp_path)
        assert len(records) == 12
        for record in records:
            assert sum(other['workers'] for other in records
                       if other['start'] <= record['start'] < other['end']) <= 2
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
        for process in locals().get('processes', []):
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def test_waiter_republishes_its_unlinked_record_and_keeps_fifo_position(tmp_path):
    module = load_script(SCRIPT, "testslots")
    holder = _spawn(tmp_path, 1, 1, 60, 'holder')
    waiter = third = None
    try:
        deadline = time.monotonic() + 5
        path = None
        while path is None:
            for candidate in (tmp_path / 'slots').glob('*.slot'):
                if json.loads(candidate.read_text()).get('granted') == 1:
                    path = candidate
            assert time.monotonic() < deadline
            time.sleep(.01)
        waiter = _spawn(tmp_path, 1, 1, .02, 'waiter')
        path = None
        while path is None:
            for candidate in (tmp_path / 'slots').glob('*.slot'):
                if json.loads(candidate.read_text()).get('label') == 'waiter':
                    path = candidate
            assert time.monotonic() < deadline
            time.sleep(.01)
        original = path.stat().st_ino
        path.unlink()
        while not path.exists():
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert path.stat().st_ino != original and module._alive(path)
        third = _spawn(tmp_path, 1, 1, .02, 'third')
        holder.kill()
        assert waiter.wait(timeout=5) == 0 and third.wait(timeout=5) == 0
        assert [record['label'] for record in _records(tmp_path)] == ['waiter', 'third']
    finally:
        for process in (holder, waiter, third):
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)


def test_concurrent_record_publication_is_complete_and_already_locked(tmp_path, monkeypatch):
    import concurrent.futures
    import threading

    module = load_script(SCRIPT, "testslots")
    monkeypatch.setenv('DEV_TEST_SLOTS_DIR', str(tmp_path / 'slots'))
    monkeypatch.setenv('DEV_TEST_BUDGET', '3')
    monkeypatch.delenv('DEV_TEST_REMOTE_LEASE', raising=False)
    monkeypatch.delenv('DEV_TEST_LEASE', raising=False)
    (tmp_path / 'slots').mkdir()
    original = module.json.dump
    finished = threading.Event()
    samples = []

    def slow_dump(document, stream):
        payload = json.dumps(document)
        middle = len(payload) // 2
        stream.write(payload[:middle])
        stream.flush()
        time.sleep(.005)
        stream.write(payload[middle:])

    monkeypatch.setattr(module.json, 'dump', slow_dump)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=13) as executor:
            observer = executor.submit(_observe_publication, module, tmp_path, finished, samples)
            futures = [executor.submit(_concurrent_lease, module, index) for index in range(12)]
            try:
                for future in futures:
                    future.result(timeout=10)
            finally:
                finished.set()
            observer.result(timeout=5)
        assert samples and all(module._valid_record(sample) for sample in samples)
        assert module.status()['in_use'] == 0
    finally:
        finished.set()
        monkeypatch.setattr(module.json, 'dump', original)


def _observe_publication(module, tmp_path, finished, samples):
    while not finished.is_set():
        with module._mutex(tmp_path / 'slots'):
            for path in (tmp_path / 'slots').glob('*.slot'):
                document = json.loads(path.read_text())
                samples.append(document)
                assert module._valid_record(document) and module._alive(path)
        time.sleep(.001)


def _concurrent_lease(module, index):
    token = module.EXPORT_LEASE.set(False)
    try:
        with module.lease(1, label=f'concurrent-{index}', say=lambda message: None):
            time.sleep(.01)
    finally:
        module.EXPORT_LEASE.reset(token)


def test_rpc_admission_survives_a_live_incomplete_record(tmp_path, monkeypatch):
    import concurrent.futures

    from poolhouse.lock import take

    rpc = _rpc_module()
    monkeypatch.setenv('DEV_TEST_SLOTS_DIR', str(tmp_path / 'slots'))
    monkeypatch.setenv('DEV_TEST_BUDGET', '2')
    directory = rpc.testslots.slots_dir()
    damaged = directory / '0-incomplete.slot'
    descriptor = os.open(damaged, os.O_RDWR | os.O_CREAT, 0o600)
    assert take(descriptor)
    damaged.write_text('{}')
    server = rpc.Admission()
    try:
        server.admitted.set()
        server.collected.set()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = [executor.submit(_consume_rpc_permit, server) for _ in range(24)]
            replies = [future.result(timeout=10) for future in futures]
        assert len(set(replies)) == 24
        deadline = time.monotonic() + 5
        while rpc.testslots.status()['in_use']:
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert not rpc.testslots.status()['waiting']
    finally:
        server.finish()
        os.close(descriptor)


def _consume_rpc_permit(server):
    connection, stream = _rpc_socket(server, server.token)
    with connection, stream:
        reply = json.loads(stream.readline())
        assert 'lease' in reply, reply
        stream.write(b'{}\n')
        stream.flush()
        return reply['lease']


def test_wait_notices_are_delayed_and_time_gated(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import pytest

    module = load_script(SCRIPT, "testslots")
    monkeypatch.setenv('DEV_TEST_SLOTS_DIR', str(tmp_path / 'slots'))
    monkeypatch.setenv('DEV_TEST_BUDGET', '1')
    monkeypatch.delenv('DEV_TEST_REMOTE_LEASE', raising=False)
    monkeypatch.delenv('DEV_TEST_LEASE', raising=False)
    clock = [0.0]
    notices = []

    def sleep(seconds):
        clock[0] += 1
        if clock[0] == 26:
            raise RuntimeError('Finished simulated wait')

    monkeypatch.setattr(module, 'time', SimpleNamespace(
        time=lambda: 100, time_ns=lambda: 100, monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(module, 'budget', lambda: 0)
    with pytest.raises(RuntimeError, match='Finished simulated wait'), module.lease(
            1, say=lambda message: notices.append((clock[0], message))):
        pass
    assert [stamp for stamp, _ in notices] == [1, 21]
    assert not list((tmp_path / 'slots').glob('*.slot'))


def test_record_removed_after_identity_check_is_republished_locked(tmp_path, monkeypatch):
    module = load_script(SCRIPT, "testslots")
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    original = module._own_records
    removed = []

    def remove_once(directory, path, record):
        if not removed:
            path.unlink()
            removed.append(path)
        return original(directory, path, record)

    monkeypatch.setattr(module, "_own_records", remove_once)
    with module.lease(1, say=lambda message: None):
        assert module._alive(removed[0])
        assert module.status()["in_use"] == 1
    assert not list((tmp_path / "slots").glob("*.slot"))


def test_the_wait_for_a_slot_is_outside_the_per_test_timeout():
    """A test queued behind other runs (the broker's queue is long when many agents test) must not be timed out for waiting: the
    admission wrapper runs first, so pytest-timeout's clock starts when the slot is held."""
    import testslots_pytest

    assert testslots_pytest.pytest_runtest_protocol.pytest_impl["tryfirst"] is True
    assert testslots_pytest.pytest_runtest_protocol.pytest_impl["hookwrapper"] is True


def test_a_long_node_id_is_admitted_with_a_bounded_label(monkeypatch):
    import contextlib
    import types

    import testslots_pytest

    labels = []

    @contextlib.contextmanager
    def request(operation, **fields):
        labels.append(fields["label"])
        yield

    monkeypatch.setattr(testslots_pytest.testslots_rpc, "request", request)
    item = types.SimpleNamespace(nodeid="tests/test_x.py::test_y[" + "z" * 600 + "]", path="tests/test_x.py",
                                 user_properties=[])
    protocol = testslots_pytest.pytest_runtest_protocol(item, None)
    next(protocol)
    with contextlib.suppress(StopIteration):
        next(protocol)
    assert len(labels[0]) <= 256 and labels[0].endswith("]")
    assert [key for key, _ in item.user_properties] == [testslots_pytest.WAIT_PROPERTY]
