"""The one runner: work starts in a process group of its own and stops as one unit, nothing outside it. Real processes throughout;
the first test is written to run on macOS, Linux and Windows alike (the Windows branch is `stop_group`'s tree sweep)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse import jobs
from poolhouse.platform import process_group_kwargs

SLEEP = [sys.executable, "-c", "import time; time.sleep(300)"]
PARENT = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
    "print('started', child.pid, flush=True)\n"
    "time.sleep(300)\n"
)


def until(check, what: str, seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.05)
    pytest.fail(what)


def _gone(pid: int) -> bool:
    return jobs.ended(pid)


def test_stopping_a_run_ends_every_process_in_its_group_and_none_beside_it(tmp_path):
    marker = tmp_path / "grandchild.pid"
    job = jobs.save(jobs.Job(kind="command", argv=(sys.executable, "-c", PARENT, str(marker)), home=tmp_path))
    bystander = subprocess.Popen(SLEEP)
    try:
        run, child = jobs.execute(job)
        until(lambda: marker.exists() and marker.read_text().strip(), "the job never started its own child")
        grandchild = int(marker.read_text())
        assert run.pid == child.pid and run.process_group == child.pid, "the run records the group it started"
        if os.name != "nt":
            assert os.getpgid(child.pid) == child.pid and os.getpgid(grandchild) == child.pid, "one group of its own"
            assert os.getpgid(bystander.pid) != child.pid
        until(lambda: "started" in Path(run.log).read_text(), "the job's output never reached its log")

        stopped = jobs.stop_run(run, reason="asked to stop", grace_s=10)

        assert stopped.outcome == "stopped" and jobs.latest(job).outcome == "stopped"
        assert jobs.conclude(run, child).outcome == "stopped", "the run that was waiting leaves it stopped"
        until(lambda: _gone(grandchild), "what the job started outlived the job")
        assert bystander.poll() is None, "a process outside the group was stopped with it"
    finally:
        bystander.kill()
        bystander.wait(timeout=10)


def test_a_run_ends_done_when_its_process_exits_zero_and_failed_with_how_it_ended_when_it_does_not(tmp_path):
    good = jobs.save(jobs.Job(kind="command", argv=(sys.executable, "-c", "print('hello')"), home=tmp_path))
    run, child = jobs.execute(good)
    ended = jobs.conclude(run, child)
    assert ended.outcome == "done" and "hello" in Path(run.log).read_text()

    bad = jobs.save(jobs.Job(kind="command", argv=(sys.executable, "-c", "raise SystemExit(3)"), home=tmp_path))
    run, child = jobs.execute(bad)
    ended = jobs.conclude(run, child)
    assert ended.outcome == "failed" and ended.reason == "exited with status 3"
    run, child = jobs.execute(bad)
    assert run.number == 2 and jobs.conclude(run, child).outcome == "failed", "a retry is the next run of the same job"


def test_the_runner_appends_to_a_log_after_its_header_and_keeps_it_private(tmp_path):
    log = tmp_path / "logs" / "one.log"
    for word in ("first", "second"):
        child = jobs.launch([sys.executable, "-c", f"print({word!r})"], log=log, env=dict(os.environ), header=[f"head: {word}"])
        assert child.wait(timeout=30) == 0
    assert log.read_text().split() == ["head:", "first", "first", "head:", "second", "second"]
    if os.name != "nt":
        assert (log.stat().st_mode & 0o777) == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="the Windows tree sweep is the first test; this one reads POSIX groups")
def test_the_fleet_runner_stops_a_job_as_one_unit_so_what_it_started_does_not_outlive_it(tmp_path):
    from poolhouse.fleet.jobs import JobRunner

    marker = tmp_path / "grandchild.pid"
    runner = JobRunner(tmp_path / "runner")
    try:
        job = runner.submit("starter", ["/bin/sh", "-c", f"sleep 300 & echo $! > {marker}; wait"], str(tmp_path))
        until(lambda: runner.jobs[job.id].state == "running" and marker.exists() and marker.read_text().strip(), "the job never started")
        grandchild = int(marker.read_text())
        assert os.getpgid(grandchild) == runner.jobs[job.id].pid, "its child is in the job's group"

        runner.stop(job.id, grace_s=10)

        assert runner.jobs[job.id].state == "stopped"
        until(lambda: _gone(grandchild), "what the job started outlived the job")
    finally:
        runner.shutdown()


def _stale(path, field):
    """Rewrite a record so it names the process that once had this number: it began an hour before the one that has it now."""
    found = json.loads(path.read_text())
    found[field] -= 3600
    path.write_text(json.dumps(found))


def _unrelated_group(tmp_path):
    """A real process group that belongs to nobody here: a leader and a child it started, and the child's number."""
    marker = tmp_path / "unrelated.pid"
    leader = subprocess.Popen([sys.executable, "-c", PARENT, str(marker)], **process_group_kwargs())
    until(lambda: marker.exists() and marker.read_text().strip(), "the unrelated group never started")
    return leader, int(marker.read_text())


def test_a_record_naming_a_number_another_process_has_now_signals_nothing(tmp_path):
    leader, child = _unrelated_group(tmp_path)
    try:
        jobs.record("old", pid=leader.pid, argv=["sweep"], log="o.log", home=tmp_path)
        _stale(tmp_path / "old.json", "created")
        assert jobs.alive("old", home=tmp_path) == 0, "the number is another process's now"

        assert jobs.stop("old", home=tmp_path, wait=1.0) == 1
        assert not (tmp_path / "old.json").exists()
        assert leader.poll() is None and not _gone(child), "an unrelated group was signalled"
    finally:
        jobs.stop_group(leader, grace_s=2.0)


def test_a_run_naming_a_number_another_process_has_now_ends_stopped_and_signals_nothing(tmp_path):
    leader, child = _unrelated_group(tmp_path)
    try:
        job = jobs.save(jobs.Job(kind="command", argv=("true",), home=tmp_path))
        run = jobs.begin(job, pid=leader.pid, process_group=leader.pid)
        assert run.process_started > 0
        _stale(tmp_path / job.id / "runs" / "1.json", "process_started")
        run = jobs.latest(job)

        assert jobs.stop_run(run, reason="asked to stop").outcome == "stopped"
        assert leader.poll() is None and not _gone(child), "an unrelated group was signalled"
    finally:
        jobs.stop_group(leader, grace_s=2.0)
