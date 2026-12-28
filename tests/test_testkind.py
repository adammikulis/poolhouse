"""Background jobs of kind test: the job table, the detached runner's lifecycle, ownership, cancel and pruning."""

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
import json, os, signal, sys, time
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
sys.path.insert(0, {str(SCRIPTS.parent / "src")!r})
import testkind

def main(argv):
    home, job = Path(os.environ["POOLHOUSE_JOBS_HOME"]), sys.argv[2]
    jobs = testkind.Jobs(json.loads((home / job / "test.json").read_text())["scope"], home)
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
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "testrun.py"
    script.write_text(RUNNER)
    (tmp_path / "tests").mkdir()
    return testkind.Jobs("project", tmp_path / "store"), script, tmp_path


def start(table, argv, owner=ALICE):
    jobs, _script, root = table
    return jobs.submit(argv, owner, root, {})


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
    assert jobs.stop(job, "bob").endswith("stopped")
    assert jobs.wait(job, 20)["state"] == "stopped"
    assert f"test: stopped by bob running in {Path.cwd()}" in (jobs.path(job) / "log").read_text()
    assert "already stopped" in jobs.stop(job, "")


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
    jobs.stop(first, "alice")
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
    jobs.stop(live, "bob")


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


@pytest.mark.parametrize("side", [[], {}, {"owner": ALICE, "root": "/"}, {"scope": ["project"]}])
def test_a_job_whose_farm_record_names_no_project_is_nobodys_blocks_no_whole_tier_and_cannot_be_reached(table, side):
    jobs, _script, root = table
    plant(jobs, "fixture-job", side, argv=["full"])
    other = testkind.Jobs("another-project", jobs.folder)
    for farm in (jobs, other):
        assert farm.ids() == [] and farm.live_full() == [] and farm.read("fixture-job") == {} and farm.spec("fixture-job") == {}
        with pytest.raises(testkind.Refused, match="no job fixture-job"):
            farm.stop("fixture-job", "alice")
    first = other.submit(["full", "0.1", "0"], BOB, root, {})
    assert other.wait(first, 20)["state"] == "done"
    assert jobs.folder.joinpath("fixture-job", testkind.SIDECAR).read_text() == json.dumps(side)


@pytest.mark.parametrize("side", [{"scope": "project", "owner": []}, {"scope": "project", "owner": {"id": []}}])
def test_submit_with_malformed_live_spec_refuses_before_creation(table, side):
    jobs, _script, root = table
    plant(jobs, "fixture-job", side)
    before = jobs.ids()
    with pytest.raises(testkind.Busy, match=r"fixture-job \(unknown\) already runs a whole tier"):
        jobs.submit(["full"], BOB, root, {})
    assert jobs.ids() == before


def test_a_test_job_is_a_job_of_the_one_store_with_its_owner_beside_it_and_its_secret_in_a_file_of_its_own(table):
    jobs, _, root = table
    job = jobs.submit(["tests/x.py", "0.1", "0"], ALICE, root, {"task": "t-1"})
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


def snapshot(folder):
    """Every file under ``folder`` with its bytes: what a call must leave as it was."""
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file() and path.suffix != ".lock"}


def test_a_project_cannot_read_stop_join_or_write_into_the_job_of_another_project(table):
    jobs, _script, root = table
    other = testkind.Jobs("another-project", jobs.folder)
    key = {"argv": ["tests/x.py", "60", "0"], "tree": "tree-a"}
    job, _ = jobs.start(["tests/x.py", "60", "0"], ALICE, root, {"key": key})
    try:
        deadline = time.monotonic() + 20
        while jobs.state(job).get("state") != "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        before = snapshot(jobs.path(job))
        assert other.ids() == [] and other.read(job) == {} and other.state(job) == {} and other.spec(job) == {}
        assert other.followers(job) == [] and other.matching(key) == "" and other.candidates(key["argv"]) == []
        for attempt in (lambda: other.stop(job, "bob"), lambda: other.stop(job, "bob", leaving=os.getpid()),
                        lambda: other.update(job, owner=BOB), lambda: other.note(job, estimate_s=1.0),
                        lambda: other.mark_running(job, os.getpid()), lambda: other.result(job, root)):
            with pytest.raises(testkind.Refused, match=f"no job {job}"):
                attempt()
        other.finish(job, {"state": "failed", "exit": 9})
        other.record_tree(job, "tree-b")
        assert other.copy_log(job, 0) == 0
        joined, again = other.start(["tests/x.py", "60", "0"], BOB, root, {"key": key})
        assert again is False and joined != job and other.ids() == [joined]
        assert jobs.state(job)["state"] == "running" and jobs.ids() == [job]
        assert snapshot(jobs.path(job)).keys() == before.keys() and jobs.details(job)["key"] == key and jobs.followers(job) == []
        assert {k: v for k, v in snapshot(jobs.path(job)).items() if k.endswith("test.json")} == {k: v for k, v in before.items() if k.endswith("test.json")}
        other.stop(joined, "bob")
    finally:
        jobs.stop(job, "alice")


def test_a_job_of_another_kind_is_refused_and_nothing_is_written_into_it(table):
    jobs, _, root = table
    bench = store.save(store.Job(kind="bench", argv=("echo", "hi"), id="bench-job-1", home=jobs.folder))
    run = store.begin(bench, pid=0)
    before = snapshot(jobs.path(bench.id))
    assert jobs.ids() == [] and jobs.read(bench.id) == {} and jobs.spec(bench.id) == {} and jobs.item(bench.id) is None
    for attempt in (lambda: jobs.stop(bench.id, "alice"), lambda: jobs.update(bench.id, owner=ALICE),
                    lambda: jobs.note(bench.id, exit=0), lambda: jobs.mark_running(bench.id, os.getpid()), lambda: jobs.result(bench.id, root)):
        with pytest.raises(testkind.Refused, match="no job bench-job-1"):
            attempt()
    jobs.finish(bench.id, {"state": "done", "exit": 0})
    jobs.record_tree(bench.id, "tree-a")
    assert snapshot(jobs.path(bench.id)) == before and not jobs.path(bench.id).joinpath(testkind.SIDECAR).exists()
    assert store.latest(bench).number == run.number and not store.latest(bench).outcome


def test_projects_share_the_store_and_each_keeps_its_own_jobs_and_its_own_whole_tier(table):
    jobs, _script, root = table
    other = testkind.Jobs("another-project", jobs.folder)
    first = jobs.submit(["full", "30", "0"], ALICE, root, {})
    try:
        second = other.submit(["full", "0.1", "0"], BOB, root, {})
        assert jobs.ids() == [first] and other.ids() == [second]
        assert other.wait(second, 20)["state"] == "done"
        with pytest.raises(testkind.Busy):
            jobs.submit(["all", "1", "0"], BOB, root, {})
    finally:
        jobs.stop(first, "alice")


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
    """`poolhouse test wait JOB` is what an agent polls with: its shell ends a command that prints nothing."""
    jobs, _script, _root = table
    job = start(table, ["x", "3", "0"])
    status = jobs.wait(job, 60, beats=True)
    shown = capsys.readouterr().out
    assert status["state"] == "done" and "working" not in shown
    assert f"test: job {job} is still running after " in shown, shown
    assert jobs.wait(job, 60) and capsys.readouterr().out == "", "a wait that is not asked to speak prints nothing"
