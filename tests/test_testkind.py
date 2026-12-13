"""Background test jobs: the job table, the detached runner's lifecycle, ownership, cancel and pruning."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import testkind  # noqa: E402
import testreuse_store as storage  # noqa: E402

from poolhouse import jobs as store  # noqa: E402

pytestmark = pytest.mark.slow

RUNNER = f'''
import os, signal, sys, time
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
sys.path.insert(0, {str(SCRIPTS.parent / "src")!r})
import testkind

jobs = testkind.Jobs("project", Path(os.environ["POOLHOUSE_JOBS_HOME"]))
job = sys.argv[2]
spec = jobs.spec(job)
if not jobs.mark_running(job, os.getpid()):
    sys.exit(4)
signal.signal(signal.SIGTERM, lambda *_: testkind.CANCEL_REQUESTED.set())
control = jobs.watch_control(job)
print("working", flush=True)
stopped = testkind.CANCEL_REQUESTED.wait(float(spec["argv"][1]))
control.close()
jobs.finish(job, {{"state": "stopped" if stopped else "done", "exit": 130 if stopped else int(spec["argv"][2]),
    "finished": time.time(), "summary": {{"ran": 1, "reused": 2}}}})
'''

ALICE = {"id": "alice"}
BOB = {"id": "bob"}


@pytest.fixture
def table(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_JOBS_HOME", str(tmp_path / "store"))
    script = tmp_path / "runner.py"
    script.write_text(RUNNER)
    (tmp_path / "tests").mkdir()
    return testkind.Jobs("project", tmp_path / "store"), script, tmp_path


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
    assert jobs.cancel(job, "bob").endswith("stopped")
    assert jobs.wait(job, 20)["state"] == "stopped"
    assert f"test: stopped by bob running in {Path.cwd()}" in (jobs.path(job) / "log").read_text()
    assert "already stopped" in jobs.cancel(job, "")


@pytest.mark.parametrize("owner", [{}, {"id": ""}, {"id": []}, None, "alice"])
def test_a_run_with_no_owner_is_not_recorded_or_started(table, owner):
    jobs, _, _ = table
    with pytest.raises(testkind.Refused, match="no valid local or workspace owner"):
        start(table, ["tests/x.py", "1", "0"], owner)
    assert jobs.ids() == []


def test_only_one_whole_tier_job_runs_at_a_time(table):
    jobs, _, root = table
    first = start(table, ["full", "30", "0"])
    with pytest.raises(testkind.Refused, match=f"job {first} \\(alice\\) already runs a whole tier"):
        start(table, ["all", "1", "0"], BOB)
    explicit = start(table, ["tests/x.py", "0.1", "0"], BOB)
    assert testkind.is_full(["full"], root) and not testkind.is_full(["all", "tests"], root)
    jobs.cancel(first, "alice")
    assert jobs.wait(explicit, 20)["state"] == "done"
    assert jobs.wait(first, 20)["state"] == "stopped"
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
    jobs.note(old, finished=time.time() - testkind.KEEP_S - 10)
    live = start(table, ["tests/x.py", "20", "0"], BOB)
    jobs.prune()
    assert old not in jobs.ids() and live in jobs.ids()
    jobs.cancel(live, "bob")


def test_a_job_another_run_pruned_meanwhile_does_not_stop_this_prune(table, monkeypatch):
    jobs, _, _ = table
    old = start(table, ["tests/x.py", "0.1", "0"])
    jobs.wait(old, 20)
    jobs.note(old, finished=time.time() - testkind.KEEP_S - 10)
    real = jobs.state

    def state_then_lose_the_job(job):
        found = real(job)
        shutil.rmtree(jobs.path(job))
        return found

    monkeypatch.setattr(jobs, "state", state_then_lose_the_job)
    jobs.prune()
    assert old not in jobs.ids()


def test_job_ids_cannot_escape_the_job_table(table):
    jobs, _, _ = table
    with pytest.raises(testkind.Refused):
        jobs.path("../../etc")
    assert storage.alive(os.getpid(), storage.process_start(os.getpid()))


def plant(jobs, job, side, argv=("all", "tests")):
    """A queued job as a damaged store might hold it: the job as every job is stored, and what the farm keeps of it as given."""
    store.save(store.Job(kind="test", argv=tuple(argv), id=job, home=jobs.folder))
    jobs.keep(job, side)


def test_live_scoped_job_uses_its_own_checkout(table, tmp_path):
    jobs, _, _ = table
    other = tmp_path / "other-checkout"
    other.mkdir()
    (other / "new_test.py").write_text("# scoped fixture\n")
    plant(jobs, "fixture-job", {"scope": "project", "root": str(other)}, argv=["all", "new_test.py"])
    assert jobs.live_full() == []
    plant(jobs, "fixture-job", {"scope": "project", "root": str(other)}, argv=["full"])
    assert jobs.live_full() == ["fixture-job"]


@pytest.mark.parametrize("changes", [{"root": None}, {"root": "relative"}, {"root": "/nonexistent-fixture-root"}, {"argv": [""]}, {"argv": []}])
def test_invalid_live_job_classification_fails_closed(table, changes):
    jobs, _, root = table
    plant(jobs, "fixture-job", {"scope": "project", "root": changes.get("root", str(root))}, argv=changes.get("argv", ["all", "tests"]))
    assert jobs.live_full() == ["fixture-job"]


def test_non_object_live_job_spec_fails_closed(table):
    jobs, _, _ = table
    plant(jobs, "fixture-job", [])
    assert jobs.live_full() == ["fixture-job"]


@pytest.mark.parametrize("side", [[], {"scope": "project", "owner": []}, {"scope": "project", "owner": {"id": []}}])
def test_submit_with_malformed_live_spec_refuses_before_creation(table, side):
    jobs, script, root = table
    plant(jobs, "fixture-job", side)
    before = jobs.ids()
    with pytest.raises(testkind.Busy, match=r"fixture-job \(unknown\) already runs a whole tier"):
        jobs.submit(["full"], BOB, root, script, {})
    assert jobs.ids() == before


def test_a_test_job_is_a_job_of_the_one_store_with_its_owner_beside_it_and_its_secret_in_a_file_of_its_own(table):
    jobs, _, root = table
    job = jobs.submit(["tests/x.py", "0.1", "0"], ALICE, root, table[1], {"task": "t-1"})
    assert jobs.wait(job, 30)["state"] == "done"
    item = store.load(job, home=jobs.folder)
    assert (item.kind, item.argv, item.requester) == ("test", ("tests/x.py", "0.1", "0"), "alice")
    assert [i.id for i in store.of_kind("test", home=jobs.folder)] == [job]
    assert store.standing(item) == "done" and store.latest(item).pid > 0
    shared = json.loads((jobs.path(job) / "job.json").read_text())
    assert set(shared) == set(store.versioned(item.as_dict(), store.VERSION))
    side = json.loads((jobs.path(job) / testkind.SIDECAR).read_text())
    assert side["owner"] == ALICE and side["root"] == str(root.resolve()) and side["scope"] == "project" and side["task"] == "t-1"
    secret = (jobs.path(job) / testkind.PRIVATE_FILE).read_text()
    assert len(secret) == 32 and not any(secret in text for text in (json.dumps(shared), json.dumps(side), (jobs.path(job) / "log").read_text()))
    if os.name == "posix":
        assert stat.S_IMODE((jobs.path(job) / testkind.PRIVATE_FILE).stat().st_mode) == 0o600


def test_projects_share_the_store_and_each_keeps_its_own_jobs_and_its_own_whole_tier(table):
    jobs, script, root = table
    other = testkind.Jobs("another-project", jobs.folder)
    first = jobs.submit(["full", "30", "0"], ALICE, root, script, {})
    try:
        second = other.submit(["full", "0.1", "0"], BOB, root, script, {})
        assert jobs.ids() == [first] and other.ids() == [second]
        assert other.wait(second, 20)["state"] == "done"
        with pytest.raises(testkind.Busy):
            jobs.submit(["all", "1", "0"], BOB, root, script, {})
    finally:
        jobs.cancel(first, "alice")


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
