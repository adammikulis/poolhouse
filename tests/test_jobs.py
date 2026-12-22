"""A command started detached, and a process group stopped as one unit -- against a real sleeping child, in ``tmp_path``, never ``~/.poolhouse``."""

from __future__ import annotations

import calendar
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import replace

import psutil
import pytest

from poolhouse import jobs, procscan
from poolhouse.lock import Busy
from poolhouse.platform import process_group_kwargs
from tests.kit.waiting import wait_until


def test_a_process_that_ignores_sigterm_is_asked_and_then_killed_once_the_wait_is_over(tmp_path):
    deaf = ("import pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "pathlib.Path(sys.argv[1]).write_text('ready')\n"
            "time.sleep(60)\n")
    ready = tmp_path / "ready"
    child = subprocess.Popen([sys.executable, "-c", deaf, str(ready)], start_new_session=True)
    try:
        wait_until(ready.is_file, what="the child is ignoring SIGTERM")
        jobs.stop_group(child.pid, grace_s=1.0)
        child.wait(timeout=10)
        assert not procscan.alive(child.pid, reap=True)
    finally:
        child.kill()
        child.wait(timeout=10)


@pytest.mark.slow
def test_detach_starts_a_real_child_in_its_own_session_and_stop_group_ends_it(tmp_path, monkeypatch):
    """The one launcher, driven: a module run detached writes its header, keeps running when this process would not, and `stop_group` ends it."""
    module = tmp_path / "sleeper" / "__init__.py"
    module.parent.mkdir()
    (module.parent / "__main__.py").write_text(
        "import sys, time\nprint('awake', flush=True)\ntime.sleep(120)\n")
    module.write_text("")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    log = tmp_path / "logs" / "sleeper.log"
    ran = jobs.detach("sleeper", ["--quietly"], log=log, lines=["commit: 0f1e2d3"])
    try:
        assert ran.pid > 0 and ran.log == log
        assert ran.command[1:] == ("-m", "sleeper", "--quietly")
        header = log.read_text().splitlines()
        assert header[:3] == ["argv: --quietly", f"started: {ran.started}", "commit: 0f1e2d3"]
        assert os.getsid(ran.pid) == ran.pid, "a session of its own, owned by no terminal"
        assert procscan.alive(ran.pid, reap=True)

        wait_until(lambda: "awake" in log.read_text(), what="the child never wrote to the log")
        jobs.stop_group(ran.pid, grace_s=10.0)
        wait_until(lambda: not procscan.alive(ran.pid, reap=True), what="the child ended")
    finally:
        with contextlib.suppress(OSError):
            os.kill(ran.pid, signal.SIGKILL)


def test_detach_writes_no_record_of_its_own(tmp_path, monkeypatch):
    """`mcp.detached` and the fleet daemon keep records of their own; a job's runs are `run_detached`'s."""
    seen: dict = {}

    class Child:
        pid = 4242

        def __init__(self, command, **kw):
            seen["command"], seen["kw"] = list(command), kw

    monkeypatch.setattr(subprocess, "Popen", Child)
    ran = jobs.detach("poolhouse.hub", ["fetch", "hf:pellard/larch/larch.gguf"],
                      log=tmp_path / "logs" / "fetch.log")

    assert ran.pid == 4242 and seen["command"][1:3] == ["-m", "poolhouse.hub"]
    assert seen["kw"]["stdin"] is subprocess.DEVNULL
    assert seen["kw"]["stderr"] is subprocess.STDOUT
    assert seen["kw"]["env"]["PYTHONUNBUFFERED"] == "1"
    assert seen["kw"].get("start_new_session") or "creationflags" in seen["kw"]
    assert list(tmp_path.glob("*.json")) == [], "no record of its own"


def test_compute_detach_keeps_current_prefix_and_isolates_imports(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    marker = tmp_path / 'executed'
    (tmp_path / 'sitecustomize.py').write_text(f'from pathlib import Path;Path({str(marker)!r}).touch()')
    for name in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'DYLD_INSERT_LIBRARIES', 'LD_PRELOAD'):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(jobs, 'source_checkout', lambda: None)
    monkeypatch.setattr(jobs.runtime, 'available', lambda: SimpleNamespace(python=tmp_path / 'unavailable-app-python'))
    children, observed = [], []
    popen = subprocess.Popen
    def spawn(*args, **kwargs):
        observed.append(kwargs['env'])
        child = popen(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(jobs.subprocess, 'Popen', spawn)
    log = tmp_path / 'child.log'
    try:
        result = jobs.detach('site', [], log=log, same_interpreter=True)
        assert children[0].wait(timeout=10) == 0
        assert result.command[:5] == (sys.executable, '-B', '-u', '-I', '-m')
        assert sys.prefix in log.read_text()
        assert not marker.exists()
        assert not any(name.startswith(('PYTHON', 'DYLD_')) or name in {'LD_PRELOAD', 'LD_AUDIT'} for name in observed[0])
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)


def test_source_compute_detach_constructs_only_the_trusted_source_path(tmp_path, monkeypatch):
    import sys

    source = jobs.source_checkout()
    assert source is not None
    children, observed = [], []
    popen = subprocess.Popen
    def spawn(*args, **kwargs):
        observed.append(kwargs['env'])
        child = popen(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setenv('PYTHONPATH', str(tmp_path / 'injected'))
    monkeypatch.setattr(jobs.subprocess, 'Popen', spawn)
    try:
        result = jobs.detach('poolhouse.agent_jobs', ['--help'], log=tmp_path / 'source.log', same_interpreter=True)
        assert children[0].wait(timeout=10) == 0
        assert result.command[:4] == (sys.executable, '-B', '-u', '-m')
        assert observed[0]['PYTHONPATH'] == str(source / 'src')
        assert 'usage: poolhouse job' in result.log.read_text()
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)


def test_compute_detach_refuses_frozen_app_as_python(tmp_path, monkeypatch):
    import sys

    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    with pytest.raises(ValueError, match='Python compute interpreter'):
        jobs.detach('poolhouse.bench', [], log=tmp_path / 'unused.log', same_interpreter=True)
    assert not (tmp_path / 'unused.log').exists()


# -- the one job record: a Job, its Runs, its check ---------------------------------------------------


def _job(tmp_path, **fields):
    return jobs.save(jobs.Job(kind=fields.pop("kind", "command"), home=tmp_path, **fields))


def _ended_child():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    return child


def test_a_job_is_stored_as_job_json_with_its_runs_beside_it(tmp_path):
    job = _job(tmp_path, argv=("echo", "hi"), device="mac", requester="agent-1",
               check=jobs.Check(file=str(tmp_path / "result.txt")))
    record = json.loads((tmp_path / job.id / "job.json").read_text())
    assert record["kind"] == "command" and record["argv"] == ["echo", "hi"]
    assert record["device"] == "mac" and record["requester"] == "agent-1" and record["created"]
    assert record["check"] == {"file": str(tmp_path / "result.txt")}

    assert jobs.load(job.id, home=tmp_path) == job, "what was written is what is read back, check included"
    assert jobs.runs(job) == [] and jobs.standing(job) == "queued"
    assert [found.id for found in jobs.listed(home=tmp_path)] == [job.id]


def test_a_folder_whose_job_json_cannot_be_read_is_not_a_job_and_does_not_stop_the_listing(tmp_path):
    job = _job(tmp_path, argv=("echo", "hi"))
    (tmp_path / "torn").mkdir()
    (tmp_path / "torn" / "job.json").write_text("{not json")
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "job.json").write_text('{"id": "bare"}')
    assert [found.id for found in jobs.listed(home=tmp_path)] == [job.id]


def test_a_run_ends_done_failed_or_stopped_and_nothing_else(tmp_path):
    job = _job(tmp_path)
    run = jobs.begin(job, log="a.log")
    assert run.number == 1 and run.outcome == "" and run.started and not run.ended
    assert jobs.standing(job) == "running"
    with pytest.raises(ValueError, match="cancelled"):
        jobs.finish(run, "cancelled")
    stopped = jobs.finish(run, "stopped", "asked to stop")
    assert (stopped.outcome, stopped.reason) == ("stopped", "asked to stop") and stopped.ended
    on_disk = json.loads((tmp_path / job.id / "runs" / "1.json").read_text())
    assert on_disk["outcome"] == "stopped" and on_disk["log"] == "a.log"
    assert jobs.standing(job) == "stopped"
    with pytest.raises(ValueError, match="already ended"):
        jobs.finish(run, "done")


def test_a_run_that_never_started_is_recorded_ended_in_one_write_with_when_it_was_due(tmp_path):
    job = _job(tmp_path)
    due = time.time() - 600
    with pytest.raises(ValueError, match="cancelled"):
        jobs.never_ran(job, "cancelled", "asked to stop", due=due)
    run = jobs.never_ran(job, "failed", "missed: asleep", due=due, now=due + 500)
    assert (run.number, run.outcome, run.reason, run.pid, run.steps) == (1, "failed", "missed: asleep", 0, ())
    assert run.started == "" and jobs.epoch(run.ended) == pytest.approx(due + 500) and run.due == due
    assert jobs.runs(job) == [run] and jobs.standing(job) == "failed"
    assert jobs.never_ran(job, "stopped", "cancelled by a person").number == 2


def test_a_run_takes_its_times_from_the_callers_clock(tmp_path):
    job = _job(tmp_path)
    run = jobs.begin(job, now=1000.0, due=990.0)
    jobs.begin_step(run, "one", now=1001.0)
    jobs.end_step(run, "done", "nothing to say", now=1002.0)
    ended = jobs.finish(run, "done", now=1003.0)
    [step] = ended.steps
    assert [jobs.epoch(at) for at in (ended.started, step.started, step.ended, ended.ended)] == [1000.0, 1001.0, 1002.0, 1003.0]
    assert jobs.runs(job)[0].due == 990.0 and step.reason == "nothing to say"


def test_the_process_of_the_step_in_flight_is_recorded_on_the_open_run_and_cleared(tmp_path):
    job = _job(tmp_path)
    run = jobs.begin(job)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **process_group_kwargs())
    try:
        held = jobs.record_process(run, child.pid)
        assert (held.pid, held.process_group) == (child.pid, child.pid) and held.process_started > 0
        cleared = jobs.record_process(run, 0)
        assert (cleared.pid, cleared.process_group, cleared.process_started) == (0, 0, 0.0)
    finally:
        child.kill()
        child.wait(timeout=10)
    jobs.finish(run, "done")
    with pytest.raises(ValueError, match="has ended"):
        jobs.record_process(run, os.getpid())


def _exited(pid: int) -> None:
    """Wait until ``pid`` has exited and waits for its parent to collect it."""
    wait_until(lambda: psutil.Process(pid).status() == psutil.STATUS_ZOMBIE, what=f"{pid} to exit")


PARENT_COLLECTS = "only a POSIX parent collects an exit status once"
EXITS_THREE = (sys.executable, "-c", "raise SystemExit(3)")


@pytest.mark.skipif(os.name != "posix", reason=PARENT_COLLECTS)
def test_recording_a_step_that_has_already_exited_leaves_its_exit_code_for_its_parent(tmp_path):
    run = jobs.begin(_job(tmp_path))
    child = jobs.launch(EXITS_THREE, log=tmp_path / "log", env=dict(os.environ))
    _exited(child.pid)
    jobs.record_process(run, child.pid)
    assert child.wait(timeout=10) == 3


@pytest.mark.skipif(os.name != "posix", reason=PARENT_COLLECTS)
@pytest.mark.parametrize("kind", ["command", "sequence"])
def test_a_command_that_fails_before_it_is_recorded_ends_failed(tmp_path, monkeypatch, kind):
    launch = jobs.launch

    def exited_at_once(*args, **kwargs):
        child = launch(*args, **kwargs)
        _exited(child.pid)
        return child

    monkeypatch.setattr(jobs, "launch", exited_at_once)
    fields = {"argv": EXITS_THREE} if kind == "command" else {"kind": "sequence", "steps": (EXITS_THREE,)}
    run = jobs.play(_job(tmp_path, **fields))
    assert run.outcome == "failed" and jobs.exit_said(3) in run.reason


@pytest.fixture
def clocks_go_back(monkeypatch):
    """A local time zone whose clocks go back an hour at 02:00 on 2026-11-01; the second 01:30 of that night."""
    if not hasattr(time, "tzset"):
        pytest.skip("this system cannot take another time zone while it runs")
    monkeypatch.setenv("TZ", "EST5EDT,M3.2.0,M11.1.0")
    time.tzset()
    yield calendar.timegm((2026, 11, 1, 6, 30, 0))
    monkeypatch.undo()
    time.tzset()


def test_a_run_time_in_the_hour_a_clock_repeats_reads_back_as_the_moment_it_was(tmp_path, clocks_go_back):
    second = clocks_go_back
    run = jobs.begin(_job(tmp_path), now=second)
    assert jobs.epoch(run.started) == second and jobs.epoch(jobs.stamp(second - 3600)) == second - 3600


def test_the_newest_run_is_the_one_begun_last_when_a_clock_went_back_between_two(tmp_path, clocks_go_back):
    second = clocks_go_back
    before, after = _job(tmp_path, kind="bench"), _job(tmp_path, kind="bench")
    jobs.begin(before, now=second - 3600 + 1200)   # 01:50, before the clocks went back
    jobs.begin(after, now=second - 1200)           # 01:10, after: later, and earlier on the clock's face
    assert jobs.newest("bench", home=tmp_path)[0].id == after.id


def test_a_retry_is_a_new_run_of_the_same_job(tmp_path):
    job = _job(tmp_path, argv=("flaky",))
    first = jobs.finish(jobs.begin(job), "failed", "exit 1")
    second = jobs.finish(jobs.begin(job), "done")
    assert (first.number, second.number) == (1, 2)
    assert [(r.number, r.outcome) for r in jobs.runs(job)] == [(1, "failed"), (2, "done")]
    assert jobs.latest(job) == second and jobs.standing(job) == "done"
    assert len(jobs.listed(home=tmp_path)) == 1, "a retry never makes a second job"


def test_a_second_run_is_refused_while_the_first_is_running(tmp_path):
    job = _job(tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        jobs.begin(job, pid=child.pid)
        with pytest.raises(Busy, match="run 1"):
            jobs.begin(job)
        assert [r.number for r in jobs.runs(job)] == [1], "the refused begin left no run behind"
    finally:
        child.kill()
        child.wait(timeout=10)


def test_resume_settles_a_run_whose_process_vanished_and_starts_the_next(tmp_path):
    job = _job(tmp_path, argv=("long",))
    child = _ended_child()
    jobs.begin(job, pid=child.pid)
    assert jobs.standing(job) == "unfinished", "its process is gone and it wrote no outcome"
    resumed = jobs.begin(job, pid=os.getpid())
    first, second = jobs.runs(job)
    assert (first.number, second.number) == (1, 2) and resumed.number == 2
    assert first.outcome == "failed" and first.ended
    assert "interruption" in first.reason and str(child.pid) in first.reason
    assert second.outcome == "" and jobs.standing(job) == "running"


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a process this user may not signal")
def test_a_run_whose_number_now_names_a_process_this_user_may_not_signal_is_not_running(tmp_path):
    job = _job(tmp_path, argv=("long",))
    run = jobs.begin(job, pid=1)
    assert jobs.standing(job) == "running", "process 1 began when the run says it did"
    jobs.write_run(replace(run, process_started=run.process_started + 10_000))
    assert jobs.standing(job) == "unfinished", "it exists and is somebody else's: it is not the run's process, which is gone"


def test_a_run_that_ends_without_its_check_holding_is_failed(tmp_path):
    produced = tmp_path / "result.txt"
    job = _job(tmp_path, check=jobs.Check(file=str(produced)))
    failed = jobs.finish(jobs.begin(job), "done")
    assert failed.outcome == "failed"
    assert "check" in failed.reason and str(produced) in failed.reason
    assert jobs.standing(job) == "failed"
    produced.write_text("ok")
    held = jobs.finish(jobs.begin(job), "done")
    assert held.outcome == "done" and held.reason == ""
    assert jobs.standing(job) == "done"


def test_a_command_check_holds_on_exit_zero_and_not_otherwise(tmp_path):
    marker = tmp_path / "made"
    script = f"import pathlib, sys; sys.exit(0 if pathlib.Path({str(marker)!r}).exists() else 3)"
    job = _job(tmp_path, check=jobs.Check(command=(sys.executable, "-c", script)))
    failed = jobs.finish(jobs.begin(job), "done")
    assert failed.outcome == "failed" and "exit 3" in failed.reason
    marker.write_text("x")
    assert jobs.finish(jobs.begin(job), "done").outcome == "done"


def test_the_check_is_asked_only_of_a_run_that_claims_to_be_done(tmp_path):
    job = _job(tmp_path, check=jobs.Check(file=str(tmp_path / "never")))
    assert jobs.finish(jobs.begin(job), "failed", "boom").reason == "boom"
    assert jobs.finish(jobs.begin(job), "stopped").outcome == "stopped"


def test_a_run_number_another_beginner_holds_is_skipped_never_overwritten(tmp_path):
    job = _job(tmp_path)
    held = tmp_path / job.id / "runs" / "1.json"
    held.parent.mkdir(parents=True)
    held.write_text('{"number": 1, "outcome": "done"}')
    run = jobs.begin(job)
    assert run.number == 2
    assert json.loads(held.read_text())["outcome"] == "done"
