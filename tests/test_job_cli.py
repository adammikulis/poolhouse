"""``poolhouse job``: the jobs of the one store added, started, waited for, followed, stopped and read, each against a real child process
in the isolated state root the suite gives every test, never ``~/.poolhouse``."""

from __future__ import annotations

import re
import subprocess
import sys
import time

import pytest

from poolhouse import isolation, jobs
from poolhouse.cli import main as poolhouse

PY = sys.executable
SLEEPS = "import time; time.sleep(60)"


def job(*words: str) -> int:
    """`poolhouse job WORDS`, through the umbrella command."""
    return poolhouse(["job", *words])


def added(capsys, *words: str) -> str:
    """Add a job and return the id the command printed."""
    capsys.readouterr()
    assert job("add", *words) == 0
    found = re.search(r"job-[0-9a-f]{10}", capsys.readouterr().out)
    assert found, "add names the job it queued"
    return found.group(0)


def test_the_command_is_called_poolhouse_job_and_has_the_verbs_of_the_design(capsys):
    with pytest.raises(SystemExit) as left:
        job("--help")
    assert left.value.code == 0
    help_ = capsys.readouterr().out
    assert "usage: poolhouse job" in help_
    for verb in ("ask", "add", "start", "status", "follow", "wait", "result", "stop", "list"):
        assert re.search(rf"\b{verb}\b", help_), verb


def test_a_job_is_added_started_waited_for_and_its_result_read(capsys):
    ident = added(capsys, "--", PY, "-c", "print('made it')")
    assert jobs.standing(jobs.load(ident)) == "queued"
    assert job("list") == 0
    listed = capsys.readouterr().out
    assert ident in listed and "command" in listed and "queued" in listed

    assert job("start", ident) == 0
    assert job("wait", ident) == 0
    assert f"{ident} done" in capsys.readouterr().out

    assert job("result", ident) == 0
    said = capsys.readouterr().out
    assert "made it" in said and "done" in said
    assert [(run.number, run.outcome) for run in jobs.runs(jobs.load(ident))] == [(1, "done")]
    assert job("list") == 0
    assert "done" in capsys.readouterr().out


def test_a_job_that_fails_says_how_and_a_second_start_is_a_second_run_of_it(capsys):
    ident = added(capsys, "--", PY, "-c", "import sys; print('no luck'); sys.exit(3)")
    assert job("start", ident) == 0
    assert job("wait", ident) == 1
    assert job("result", ident) == 1
    said = capsys.readouterr().out
    assert "failed" in said and "exit" in said and "no luck" in said
    assert job("start", ident) == 0
    assert job("wait", ident) == 1
    assert [run.number for run in jobs.runs(jobs.load(ident))] == [1, 2], "a retry is a run of the same job, never a second job"
    assert len(jobs.listed()) == 1


def test_a_check_that_does_not_hold_makes_the_run_failed(tmp_path, capsys):
    ident = added(capsys, "--check-file", str(tmp_path / "made.txt"), "--", PY, "-c", "pass")
    assert job("start", ident) == 0
    assert job("wait", ident) == 1
    assert job("result", ident) == 1
    assert "check did not hold" in capsys.readouterr().out
    ident = added(capsys, "--check-file", str(tmp_path / "made.txt"), "--", PY, "-c", f"open({str(tmp_path / 'made.txt')!r}, 'w').close()")
    assert job("start", ident) == 0
    assert job("wait", ident) == 0


def test_follow_prints_the_log_of_a_run(capsys):
    ident = added(capsys, "--", PY, "-c", "print('line one'); print('line two')")
    assert job("start", ident) == 0
    assert job("follow", ident) == 0
    said = capsys.readouterr().out
    assert "line one" in said and "line two" in said


def test_stop_ends_the_run_and_the_group_it_started(capsys):
    ident = added(capsys, "--", "sh", "-c", f"{PY} -c '{SLEEPS}' & wait")
    assert job("start", ident) == 0
    run = jobs.latest(jobs.load(ident))
    assert run is not None and not run.outcome and run.pid and run.process_group == run.pid
    assert job("status", ident) == 0
    assert "running" in capsys.readouterr().out

    assert job("stop", ident) == 0
    assert "stopped" in capsys.readouterr().out
    stopped = jobs.latest(jobs.load(ident))
    assert stopped is not None and stopped.outcome == "stopped"
    deadline = time.time() + 30
    while not jobs.ended(run.pid) and time.time() < deadline:
        time.sleep(0.05)
    assert jobs.ended(run.pid)
    assert job("wait", ident) == 1, "a stopped run is not a done one"


def test_status_lists_the_jobs_of_the_store_and_the_pid_files_of_the_kinds_not_yet_moved(capsys):
    ident = added(capsys, "--", PY, "-c", "pass")
    child = subprocess.Popen([PY, "-c", SLEEPS])
    try:
        jobs.record("runner", pid=child.pid, argv=["notes.pdf"], log="runner.log")
        assert job("status") == 0
        said = capsys.readouterr().out
        assert ident in said and "queued" in said
        assert f"runner: running (pid {child.pid})" in said
    finally:
        child.kill()
        child.wait(timeout=10)


def test_a_job_that_is_not_there_is_refused_by_name(capsys):
    assert job("start", "job-0000000000") == 2
    assert "job-0000000000" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        job("add")


def test_an_unattended_agent_and_what_it_starts_can_neither_add_nor_start_a_job(monkeypatch, capsys):
    ident = added(capsys, "--", PY, "-c", "print('never')")
    monkeypatch.setattr(isolation.ancestry, "unattended", lambda: True)
    for words in (("add", "--", PY, "-c", "print('queued by nobody')"), ("start", ident)):
        assert job(*words) == 2, words
    assert [stored.id for stored in jobs.listed()] == [ident]
    assert jobs.runs(jobs.load(ident)) == []
