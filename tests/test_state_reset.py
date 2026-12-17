"""The install-time reset of the one-job rename: the old state goes once, at the first start of the new build, and a running job makes it wait.

Everything runs against a temporary state root; the account's own state is never named.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from poolhouse import jobs, state_reset

REPO = Path(__file__).resolve().parent.parent


def old_state(root: Path) -> None:
    for name in state_reset.CLEARED:
        (root / name / "inner").mkdir(parents=True)
        (root / name / "inner" / "record.json").write_text("{}", encoding="utf-8")
    (root / "keystore").mkdir()
    (root / "keystore" / "master").write_text("key", encoding="utf-8")
    (root / "models").mkdir()


def test_the_first_start_clears_the_old_state_and_keeps_the_rest(tmp_path):
    old_state(tmp_path)
    cleared = state_reset.apply(tmp_path)
    assert sorted(cleared) == sorted(state_reset.CLEARED)
    assert not any((tmp_path / name).exists() for name in state_reset.CLEARED)
    assert (tmp_path / "keystore" / "master").read_text(encoding="utf-8") == "key" and (tmp_path / "models").is_dir()
    assert not state_reset.pending(tmp_path)


def test_a_second_start_clears_nothing_it_was_given_since(tmp_path):
    old_state(tmp_path)
    state_reset.apply(tmp_path)
    (tmp_path / "jobs" / "new").mkdir(parents=True)
    assert state_reset.apply(tmp_path) == []
    assert (tmp_path / "jobs" / "new").is_dir()


def test_a_state_root_with_nothing_in_it_only_gets_the_mark(tmp_path):
    root = tmp_path / "fresh"
    assert state_reset.apply(root) == []
    assert (root / state_reset.MARK).read_text(encoding="utf-8").strip() == state_reset.GENERATION


def test_a_running_job_makes_the_reset_wait_and_the_next_start_does_it(tmp_path):
    old_state(tmp_path)
    store = tmp_path / "jobs"
    job = jobs.save(jobs.Job(kind="command", argv=("sleep", "1"), home=store))
    run = jobs.begin(job, pid=os.getpid())
    assert state_reset.apply(tmp_path) == []
    assert (tmp_path / "cards" / "inner" / "record.json").exists() and state_reset.pending(tmp_path)
    jobs.finish(run, "done")
    assert "cards" in state_reset.apply(tmp_path)
    assert not (tmp_path / "jobs").exists()


def test_every_retired_folder_of_the_contract_is_cleared():
    rows = tomllib.loads((REPO / "contracts" / "state-folders.toml").read_text(encoding="utf-8"))["folder"]
    assert {row["name"] for row in rows if row.get("retired")} <= set(state_reset.CLEARED)


@contextlib.contextmanager
def living():
    """A real process that lives while the block runs: the pid an old record names."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        yield child.pid
    finally:
        child.kill()
        child.wait()


def test_a_long_commands_record_of_the_old_build_naming_a_live_process_makes_it_wait(tmp_path):
    old_state(tmp_path)
    with living() as pid:
        (tmp_path / "jobs" / "bench.json").write_text(json.dumps({"pid": pid, "argv": ["sleep"]}), encoding="utf-8")
        assert state_reset.apply(tmp_path) == []
        assert (tmp_path / "jobs" / "bench.json").exists() and state_reset.pending(tmp_path)
    assert "jobs" in state_reset.apply(tmp_path)


def test_an_agents_record_of_the_old_build_naming_a_live_process_makes_it_wait(tmp_path):
    old_state(tmp_path)
    (tmp_path / "delegates" / "agent-x").mkdir()
    with living() as pid:
        (tmp_path / "delegates" / "agent-x" / "job.json").write_text(json.dumps({"pid": pid}), encoding="utf-8")
        assert state_reset.apply(tmp_path) == []
        assert (tmp_path / "delegates" / "agent-x" / "job.json").exists()
    assert "delegates" in state_reset.apply(tmp_path)


def test_a_record_naming_a_process_that_has_ended_or_none_does_not_make_it_wait(tmp_path):
    old_state(tmp_path)
    with living() as pid:
        gone = pid
    (tmp_path / "jobs" / "ingest.json").write_text(json.dumps({"pid": gone}), encoding="utf-8")
    (tmp_path / "jobs" / "train.json").write_text(json.dumps({"pid": 0}), encoding="utf-8")
    (tmp_path / "jobs" / "bad.json").write_text("not json", encoding="utf-8")
    assert "jobs" in state_reset.apply(tmp_path)


def test_a_moved_job_store_is_looked_at_and_only_its_job_records_are_cleared(tmp_path):
    old_state(tmp_path)
    moved = tmp_path.parent / (tmp_path.name + "-store")
    (moved / "20261213-aaaa").mkdir(parents=True)
    (moved / "20261213-aaaa" / "job.json").write_text("{}", encoding="utf-8")
    (moved / "20261213-aaaa" / "runs").mkdir()
    (moved / "20261213-aaaa" / "runs" / "1.json").write_text("{}", encoding="utf-8")
    (moved / "notes").mkdir()
    (moved / "notes" / "keep.txt").write_text("mine", encoding="utf-8")
    (moved / "readme.txt").write_text("mine", encoding="utf-8")
    with living() as pid:
        (moved / "bench.json").write_text(json.dumps({"pid": pid}), encoding="utf-8")
        assert state_reset.apply(tmp_path, moved) == []
    assert "jobs" in state_reset.apply(tmp_path, moved)
    assert sorted(path.name for path in moved.iterdir()) == ["notes", "readme.txt"], "the folder and what is not a job record stay"
    assert (moved / "notes" / "keep.txt").read_text(encoding="utf-8") == "mine"
    assert (tmp_path / "jobs").exists(), "the folder of the state root is not the store that was moved"


def test_a_job_store_that_is_the_state_root_or_holds_it_makes_the_reset_refuse(tmp_path):
    root = tmp_path / "state"
    old_state(root)
    for store in (root, tmp_path):
        assert state_reset.apply(root, store) == []
        assert (root / "keystore" / "master").exists() and (root / "cards").exists() and state_reset.pending(root)


def test_the_daemon_takes_its_sole_lock_before_the_reset(monkeypatch):
    from poolhouse.fleet import daemon

    class Runtime:
        root = Path("unused")

        def __init__(self, options):
            pass

        def configure(self):
            pass

        def services(self):
            raise AssertionError("a start that is not the sole one must not go on")

    @contextlib.contextmanager
    def running(root):
        yield False

    def reset(*args):
        raise AssertionError("the reset ran in a start that does not hold the sole lock")

    monkeypatch.setattr(daemon, "DaemonRuntime", Runtime)
    monkeypatch.setattr(daemon, "name_process", lambda name: None)
    monkeypatch.setattr(daemon.autostart_guard, "running", running)
    monkeypatch.setattr(daemon.state_reset, "apply", reset)
    daemon.serve(object())


def test_a_folder_that_cannot_be_removed_stays_and_the_mark_waits_for_the_next_start(tmp_path):
    old_state(tmp_path)
    locked = tmp_path / "workspace" / "inner"
    locked.chmod(0o500)
    try:
        if os.access(locked, os.W_OK):
            return   # the account can write anywhere (an administrator): nothing to refuse
        cleared = state_reset.apply(tmp_path)
        assert "workspace" not in cleared and (locked / "record.json").exists() and state_reset.pending(tmp_path)
    finally:
        locked.chmod(0o700)
    assert "workspace" in state_reset.apply(tmp_path) and not state_reset.pending(tmp_path)


def test_a_path_that_vanishes_while_it_is_removed_is_done(tmp_path, monkeypatch):
    old_state(tmp_path)
    real = shutil.rmtree

    def raced(path, *args, **kwargs):
        real(path, *args, **kwargs)
        raise FileNotFoundError(path)

    monkeypatch.setattr(state_reset.shutil, "rmtree", raced)
    assert sorted(state_reset.apply(tmp_path)) == sorted(state_reset.CLEARED) and not state_reset.pending(tmp_path)


def test_a_run_begun_with_no_process_yet_and_a_job_with_no_run_make_it_wait_until_they_end(tmp_path):
    old_state(tmp_path)
    shutil.rmtree(tmp_path / "jobs")
    job = jobs.save(jobs.Job(kind="command", argv=("x",), home=tmp_path / "jobs"))
    assert state_reset.apply(tmp_path) == [], "a job just created has not run yet and may be about to"
    run = jobs.begin(job)
    assert run.pid == 0 and state_reset.apply(tmp_path) == [], "a run begun with no process yet is running"
    assert (tmp_path / "cards").exists() and state_reset.pending(tmp_path)
    jobs.finish(run, "stopped")
    assert "jobs" in state_reset.apply(tmp_path)


def test_a_moved_store_loses_only_job_folders_and_kind_records_never_other_json_or_folders(tmp_path):
    old_state(tmp_path)
    moved = tmp_path.parent / (tmp_path.name + "-narrow")
    job = jobs.save(jobs.Job(kind="command", argv=("x",), home=moved))
    jobs.finish(jobs.begin(job, pid=0), "done")
    (moved / job.id / "runs" / "1.log").write_text("out", encoding="utf-8")
    (moved / "bench.json").write_text("{}", encoding="utf-8")
    (moved / "package.json").write_text("{}", encoding="utf-8")
    (moved / "models").mkdir()
    (moved / "models" / "index.json").write_text("{}", encoding="utf-8")
    (moved / "project").mkdir()
    (moved / "project" / "job.json").write_text("{}", encoding="utf-8")
    (moved / "project" / "runs").mkdir()
    (moved / "project" / "runs" / "notes.txt").write_text("mine", encoding="utf-8")
    kept = jobs.save(jobs.Job(kind="command", argv=("y",), home=moved))
    jobs.finish(jobs.begin(kept, pid=0), "done")
    (moved / kept.id / "src").mkdir()
    (moved / kept.id / "src" / "main.py").write_text("mine", encoding="utf-8")
    (moved / job.id / "job.lock").write_text("", encoding="utf-8")
    (moved / job.id / "watch.log").write_text("", encoding="utf-8")
    assert "jobs" in state_reset.apply(tmp_path, moved)
    assert sorted(path.name for path in moved.iterdir()) == sorted(["models", "package.json", "project", kept.id])
    assert (moved / kept.id / "src" / "main.py").exists(), "a folder that holds anything besides a job's own files is not removed whole"
    assert (moved / "models" / "index.json").exists() and (moved / "project" / "runs" / "notes.txt").exists()


def test_a_mark_that_cannot_be_read_does_not_wipe_a_marked_root(tmp_path, monkeypatch):
    old_state(tmp_path)
    (tmp_path / state_reset.MARK).write_text(state_reset.GENERATION + "\n", encoding="utf-8")
    real = Path.read_text

    def flaky(self, *args, **kwargs):
        if self.name == state_reset.MARK:
            raise PermissionError(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert state_reset.apply(tmp_path) == []
    monkeypatch.undo()
    assert all((tmp_path / name).exists() for name in state_reset.CLEARED) and not state_reset.pending(tmp_path)


def _stamp(seconds: float) -> str:
    return jobs.stamp(seconds)[:19]


def test_a_record_whose_number_a_later_process_reuses_does_not_make_it_wait(tmp_path):
    old_state(tmp_path)
    (tmp_path / "delegates" / "agent-x").mkdir()
    with living() as pid:
        long_ago = jobs.started_at(pid) - 86400
        (tmp_path / "delegates" / "agent-x" / "job.json").write_text(
            json.dumps({"pid": pid, "started": _stamp(long_ago)}), encoding="utf-8")
        (tmp_path / "jobs" / "bench.json").write_text(json.dumps({"pid": pid, "process_started": long_ago}), encoding="utf-8")
        assert "delegates" in state_reset.apply(tmp_path), "a live process that began a day after the record is not that work"


def test_a_genuinely_live_old_process_makes_it_wait_by_start_time_too(tmp_path):
    old_state(tmp_path)
    with living() as pid:
        mine = jobs.started_at(pid)
        (tmp_path / "jobs" / "bench.json").write_text(json.dumps({"pid": pid, "process_started": mine}), encoding="utf-8")
        assert state_reset.apply(tmp_path) == []
    (tmp_path / "jobs" / "bench.json").write_text(json.dumps({"pid": 0}), encoding="utf-8")
    with living() as pid:
        (tmp_path / "jobs" / "train.json").write_text(json.dumps({"pid": pid, "started": _stamp(jobs.started_at(pid) + 1)}), encoding="utf-8")
        assert state_reset.apply(tmp_path) == [], "a record written just after its process began is that process"


def test_a_record_with_no_start_or_an_unreadable_one_makes_it_wait(tmp_path):
    old_state(tmp_path)
    with living() as pid:
        (tmp_path / "jobs" / "bench.json").write_text(json.dumps({"pid": pid}), encoding="utf-8")
        (tmp_path / "jobs" / "train.json").write_text(json.dumps({"pid": pid, "started": "not a time"}), encoding="utf-8")
        assert state_reset.apply(tmp_path) == []
        (tmp_path / "jobs" / "bench.json").unlink()
        assert state_reset.apply(tmp_path) == []


def test_a_live_process_whose_start_cannot_be_read_makes_it_wait(tmp_path, monkeypatch):
    old_state(tmp_path)
    with living() as pid:
        (tmp_path / "jobs" / "bench.json").write_text(json.dumps({"pid": pid, "process_started": 1.0}), encoding="utf-8")
        monkeypatch.setattr(jobs, "started_at", lambda number: 0.0)
        assert state_reset.apply(tmp_path) == []


def test_a_run_of_the_store_whose_number_a_later_process_reuses_does_not_make_it_wait(tmp_path):
    old_state(tmp_path)
    shutil.rmtree(tmp_path / "jobs")
    with living() as pid:
        job = jobs.save(jobs.Job(kind="command", argv=("x",), home=tmp_path / "jobs"))
        jobs.write_run(jobs.Run(job=job.id, number=1, started=_stamp(jobs.started_at(pid) - 86400), pid=pid,
                                process_started=jobs.started_at(pid) - 86400, home=job.home))
        assert "jobs" in state_reset.apply(tmp_path)


def runner_records(root: Path) -> Path:
    from poolhouse.fleet import runtime_paths

    return runtime_paths.runner_store(runtime_paths.files_root(root / "traind"))


def test_the_job_runners_records_of_the_old_build_are_cleared_and_the_runner_starts_on_the_clean_folder(tmp_path):
    from poolhouse.fleet.jobs import JobRunner

    old_state(tmp_path)
    store = runner_records(tmp_path)
    (store / "job-old").mkdir(parents=True)
    (store / "job-old" / "job.json").write_text(json.dumps({"version": 0, "id": "job-old"}), encoding="utf-8")
    (tmp_path / "traind" / "settings.json").write_text("{}", encoding="utf-8")
    assert "runner" in state_reset.apply(tmp_path)
    assert not store.exists() and (tmp_path / "traind" / "settings.json").exists()
    runner = JobRunner(tmp_path / "traind")
    try:
        assert runner.jobs == {}
    finally:
        runner.shutdown()
    assert state_reset.apply(tmp_path) == [], "a marked root clears nothing again"
    assert (store / ".runner.lock").exists()


def test_a_live_process_of_the_runners_old_records_makes_it_wait(tmp_path):
    old_state(tmp_path)
    store = runner_records(tmp_path)
    store.mkdir(parents=True)
    with living() as pid:
        (store / "bench.json").write_text(json.dumps({"pid": pid}), encoding="utf-8")
        assert state_reset.apply(tmp_path) == [] and store.exists()
    assert "runner" in state_reset.apply(tmp_path)


def test_a_runner_store_that_is_a_link_leaves_what_it_points_to(tmp_path):
    old_state(tmp_path)
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    (outside / "keep").mkdir(parents=True)
    store = runner_records(tmp_path)
    store.parent.mkdir(parents=True)
    store.symlink_to(outside, target_is_directory=True)
    assert "runner" in state_reset.apply(tmp_path)
    assert not store.exists() and not store.is_symlink() and (outside / "keep").is_dir()


def test_a_runner_store_moved_out_of_the_state_root_loses_only_its_job_folders(tmp_path):
    old_state(tmp_path)
    moved = tmp_path.parent / (tmp_path.name + "-runner")
    job = jobs.save(jobs.Job(kind="command", argv=("x",), home=moved))
    jobs.finish(jobs.begin(job, pid=0), "done")
    (moved / "mine.txt").write_text("mine", encoding="utf-8")
    assert "runner" in state_reset.apply(tmp_path, runner=moved)
    assert sorted(path.name for path in moved.iterdir()) == ["mine.txt"]


def test_a_runner_store_that_holds_the_state_root_is_left_alone(tmp_path):
    root = tmp_path / "state"
    old_state(root)
    assert "runner" not in state_reset.apply(root, runner=tmp_path)
    assert (root / "keystore" / "master").exists()
