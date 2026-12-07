"""Background test jobs: the job table, the detached runner's lifecycle, ownership, cancel and pruning."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import testjobs  # noqa: E402
import testreuse_store as storage  # noqa: E402

pytestmark = pytest.mark.slow

RUNNER = f'''
import os, signal, sys, time
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
sys.path.insert(0, {str(SCRIPTS.parent / "src")!r})
import testjobs
import testreuse_store as storage

jobs = testjobs.Jobs(Path(os.environ["JOBS_HOME"]))
job = sys.argv[2]
spec = jobs.read(job, "spec.json")
me = {{"pid": os.getpid(), "started": storage.process_start(os.getpid())}}
jobs.mark_running(job, me)
signal.signal(signal.SIGTERM, lambda *_: testjobs.CANCEL_REQUESTED.set())
control = jobs.watch_control(job)
print("working", flush=True)
cancelled = testjobs.CANCEL_REQUESTED.wait(float(spec["argv"][1]))
control.close()
jobs.finish(job, {{"state": "cancelled" if cancelled else "done", "exit": 130 if cancelled else int(spec["argv"][2]),
    "finished": time.time(), "summary": {{"ran": 1, "reused": 2}}, **me}})
'''

ALICE = {"id": "alice"}
BOB = {"id": "bob"}


@pytest.fixture
def table(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBS_HOME", str(tmp_path / "store"))
    script = tmp_path / "runner.py"
    script.write_text(RUNNER)
    (tmp_path / "tests").mkdir()
    return testjobs.Jobs(tmp_path / "store"), script, tmp_path


def start(table, argv, owner=ALICE):
    jobs, script, root = table
    return jobs.submit(argv, owner, root, script, {})


def test_submit_returns_at_once_and_the_job_survives_to_completion(table):
    jobs, _, root = table
    began = time.monotonic()
    job = start(table, ["tests/x.py", "1.5", "0"])
    assert time.monotonic() - began < 1.0 and jobs.state(job)["state"] in ("queued", "running")
    done = jobs.wait(job, 30)
    assert done["state"] == "done" and done["exit"] == 0 and done["summary"] == {"ran": 1, "reused": 2}
    assert "working" in (jobs.path(job) / "log").read_text()
    assert jobs.result(job, root)["failing"] == []


def test_cancel_stops_a_running_job_for_anyone_and_logs_who(table):
    jobs, _, _ = table
    job = start(table, ["tests/x.py", "60", "0"])
    deadline = time.monotonic() + 20
    while jobs.state(job).get("state") != "running" and time.monotonic() < deadline:
        time.sleep(0.1)
    time.sleep(0.5)
    assert jobs.cancel(job, "bob").endswith("cancelled")
    assert jobs.wait(job, 20)["state"] == "cancelled"
    assert f"test: cancelled by bob running in {Path.cwd()}" in (jobs.path(job) / "log").read_text()
    assert "already cancelled" in jobs.cancel(job, "")


@pytest.mark.parametrize("owner", [{}, {"id": ""}, {"id": []}, None, "alice"])
def test_a_run_with_no_owner_is_not_recorded_or_started(table, owner):
    jobs, _, _ = table
    with pytest.raises(testjobs.Refused, match="no valid local or workspace owner"):
        start(table, ["tests/x.py", "1", "0"], owner)
    assert jobs.ids() == []


def test_only_one_whole_tier_job_runs_at_a_time(table):
    jobs, _, root = table
    first = start(table, ["full", "30", "0"])
    with pytest.raises(testjobs.Refused, match=f"job {first} \\(alice\\) already runs a whole tier"):
        start(table, ["all", "1", "0"], BOB)
    explicit = start(table, ["tests/x.py", "0.1", "0"], BOB)
    assert testjobs.is_full(["full"], root) and not testjobs.is_full(["all", "tests"], root)
    jobs.cancel(first, "alice")
    assert jobs.wait(explicit, 20)["state"] == "done"
    assert jobs.wait(first, 20)["state"] == "cancelled"
    assert start(table, ["full", "0.1", "0"], BOB)


def test_a_job_whose_runner_died_is_reported_failed(table):
    jobs, _, _ = table
    job = start(table, ["tests/x.py", "60", "0"])
    time.sleep(1.0)
    status = jobs.read(job)
    os.kill(int(status["pid"]), 9)
    deadline = time.monotonic() + 20
    while jobs.state(job)["state"] != "failed" and time.monotonic() < deadline:
        time.sleep(0.2)
    assert jobs.state(job)["state"] == "failed"
    assert jobs.live_full() == []


def test_failing_node_ids_come_from_the_kept_junit(table):
    jobs, _, root = table
    job = start(table, ["tests/x.py", "0.1", "1"])
    jobs.wait(job, 20)
    (jobs.path(job) / "junit-1.xml").write_text(
        '<testsuites><testsuite><testcase classname="tests.test_x" name="test_a"><failure/></testcase>'
        '<testcase classname="tests.test_x" name="test_b"/></testsuite></testsuites>')
    result = jobs.result(job, root)
    assert result["exit"] == 1 and result["failing"] == ["tests/test_x.py::test_a"]
    assert result["junit"] == [str(jobs.path(job) / "junit-1.xml")]


def test_old_finished_jobs_are_pruned_and_live_ones_kept(table):
    jobs, _, _ = table
    old = start(table, ["tests/x.py", "0.1", "0"])
    jobs.wait(old, 20)
    status = jobs.read(old)
    status["finished"] = time.time() - testjobs.KEEP_S - 10
    jobs.write(old, "status.json", status)
    live = start(table, ["tests/x.py", "20", "0"], BOB)
    jobs.prune()
    assert old not in jobs.ids() and live in jobs.ids()
    jobs.cancel(live, "bob")


def test_a_job_another_run_pruned_meanwhile_does_not_stop_this_prune(table, monkeypatch):
    jobs, _, _ = table
    old = start(table, ["tests/x.py", "0.1", "0"])
    jobs.wait(old, 20)
    status = jobs.read(old)
    status["finished"] = time.time() - testjobs.KEEP_S - 10
    jobs.write(old, "status.json", status)
    real = jobs.state

    def state_then_lose_the_job(job):
        found = real(job)
        for child in jobs.path(job).iterdir():
            child.unlink()
        jobs.path(job).rmdir()
        return found

    monkeypatch.setattr(jobs, "state", state_then_lose_the_job)
    jobs.prune()
    assert old not in jobs.ids()


def test_job_ids_cannot_escape_the_job_table(table):
    jobs, _, _ = table
    with pytest.raises(testjobs.Refused):
        jobs.path("../../etc")
    assert storage.alive(os.getpid(), storage.process_start(os.getpid()))


def test_live_scoped_job_uses_its_own_checkout(table, tmp_path):
    jobs, _, _ = table
    other = tmp_path / "other-checkout"
    other.mkdir()
    (other / "new_test.py").write_text("# scoped fixture\n")
    jobs.write("fixture-job", "spec.json", {"root": str(other), "argv": ["all", "new_test.py"]})
    jobs.write("fixture-job", "status.json", {"state": "queued", "at": time.time()})
    assert jobs.live_full() == []
    jobs.write("fixture-job", "spec.json", {"root": str(other), "argv": ["full"]})
    assert jobs.live_full() == ["fixture-job"]


@pytest.mark.parametrize("changes", [{"root": None}, {"root": "relative"},
    {"root": "/nonexistent-fixture-root"}, {"argv": None}, {"argv": "all"}, {"argv": ["all", 3]}, {"argv": [""]}, {"argv": []}])
def test_invalid_live_job_classification_fails_closed(table, changes):
    jobs, _, root = table
    jobs.write("fixture-job", "spec.json", {"root": str(root), "argv": ["all", "tests"], **changes})
    jobs.write("fixture-job", "status.json", {"state": "queued", "at": time.time()})
    assert jobs.live_full() == ["fixture-job"]


def test_non_object_live_job_spec_fails_closed(table):
    jobs, _, _ = table
    jobs.write("fixture-job", "spec.json", [])
    jobs.write("fixture-job", "status.json", {"state": "queued", "at": time.time()})
    assert jobs.live_full() == ["fixture-job"]


@pytest.mark.parametrize("spec", [[], {"owner": []}, {"owner": {"id": []}}])
def test_submit_with_malformed_live_spec_refuses_before_creation(table, spec):
    jobs, script, root = table
    jobs.write("fixture-job", "spec.json", spec)
    jobs.write("fixture-job", "status.json", {"state": "queued", "at": time.time()})
    before = jobs.ids()
    with pytest.raises(testjobs.Busy, match=r"fixture-job \(unknown\) already runs a whole tier"):
        jobs.submit(["full"], BOB, root, script, {})
    assert jobs.ids() == before


@pytest.fixture
def beating(table, monkeypatch):
    """A follower that speaks after half a second of silence."""
    monkeypatch.setattr(sys.modules[type(table[0]).__module__], "HEARTBEAT_S", 0.5)   # the module of the job table


def test_a_followed_job_that_prints_nothing_says_it_is_still_going(table, beating, capsys):
    """An agent's shell ends a command that prints nothing and uses no processor time: the follower of a queued or slow run is to be heard from."""
    jobs, _script, _root = table
    job = start(table, ["x", "3", "0"])
    status = jobs.wait(job, 60, tail=True)
    shown = capsys.readouterr().out
    assert status["state"] == "done" and "working" in shown
    assert f"test: job {job} is still running after " in shown, shown


def test_a_wait_that_prints_no_log_says_the_job_is_still_going_too(table, beating, capsys):
    """`scripts/test wait JOB` is what an agent polls with: its shell ends a command that prints nothing."""
    jobs, _script, _root = table
    job = start(table, ["x", "3", "0"])
    status = jobs.wait(job, 60, beats=True)
    shown = capsys.readouterr().out
    assert status["state"] == "done" and "working" not in shown
    assert f"test: job {job} is still running after " in shown, shown
    assert jobs.wait(job, 60) and capsys.readouterr().out == "", "a wait that is not asked to speak prints nothing"
