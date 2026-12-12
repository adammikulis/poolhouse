"""A record for a long command, shared by anything that detaches: record, alive, wait,
stop, status -- against a real sleeping child, in ``tmp_path``, never ``~/.poolhouse``."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from poolhouse import jobs
from poolhouse.lock import Busy


def _until(ready, what, seconds=30.0):
    deadline = time.time() + seconds
    while not ready():
        assert time.time() < deadline, f"timed out waiting until {what}"
        time.sleep(0.02)


def test_record_and_alive_track_a_real_child(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        job = jobs.record("bench", pid=child.pid, argv=["sweep", "--serve", "tiny"],
                          log="bench.log", home=tmp_path)
        assert job.kind == "bench" and job.pid == child.pid and job.home == tmp_path
        record = json.loads((tmp_path / "bench.json").read_text())
        assert record["pid"] == child.pid
        assert record["argv"] == ["sweep", "--serve", "tiny"]
        assert record["log"] == "bench.log" and record["started"]

        assert jobs.alive("bench", home=tmp_path) == child.pid
        assert jobs.alive("ingest", home=tmp_path) == 0, "a kind never recorded is never alive"
    finally:
        child.kill()
        child.wait(timeout=10)
    assert jobs.alive("bench", home=tmp_path) == 0, "the pid ended, whatever the file says"


def test_a_second_record_is_refused_while_the_first_is_alive(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        jobs.record("bench", pid=child.pid, argv=["sweep"], log="a.log", home=tmp_path)
        with pytest.raises(Busy, match=str(child.pid)):
            jobs.record("bench", pid=os.getpid(), argv=["sweep"], log="b.log", home=tmp_path)
        record = json.loads((tmp_path / "bench.json").read_text())
        assert record["pid"] == child.pid, "the refused record never overwrote the first"

        # a caller whose own concurrency is handled elsewhere opts out
        job = jobs.record("bench", pid=os.getpid(), argv=["sweep", "2"], log="b.log",
                          home=tmp_path, refuse_if_alive=False)
        assert job.pid == os.getpid()
    finally:
        child.kill()
        child.wait(timeout=10)


def test_wait_blocks_until_the_recorded_pid_ends_and_says_so(tmp_path, capsys):
    assert jobs.wait("train", home=tmp_path) == 0
    assert "no train job is running" in capsys.readouterr().out

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
    jobs.record("train", pid=child.pid, argv=["run"], log="t.log", home=tmp_path)
    assert jobs.wait("train", home=tmp_path, every=0.05) == 0
    said = capsys.readouterr().out
    assert f"the train job (pid {child.pid}) has ended" in said
    assert child.wait(timeout=10) == 0


def test_stop_signals_the_recorded_pid_and_clears_the_record(tmp_path, capsys):
    assert jobs.stop("bench", home=tmp_path) == 1
    assert "no bench job is recorded" in capsys.readouterr().out

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    jobs.record("bench", pid=child.pid, argv=["sweep"], log="s.log", home=tmp_path)
    try:
        assert jobs.stop("bench", home=tmp_path) == 0
        child.wait(timeout=10)          # stop waits for it, and reaps it if it is a child
        said = capsys.readouterr().out
        assert f"stopped the bench job (pid {child.pid})" in said
        assert not (tmp_path / "bench.json").exists()
    finally:
        if child.poll() is None:
            child.kill()


def test_stop_says_so_when_the_pid_has_already_gone(tmp_path, capsys):
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=10)
    jobs.record("bench", pid=child.pid, argv=[], log="", home=tmp_path)
    assert jobs.stop("bench", home=tmp_path) == 1
    assert "had already ended" in capsys.readouterr().out
    assert not (tmp_path / "bench.json").exists()


def test_stop_says_still_ending_when_the_child_holds_out(tmp_path, capsys):
    """A child that ignores SIGTERM for a while is reported as still ending, and its record
    stays -- so a caller checking `alive` first never starts a second job beside it."""
    deaf = ("import pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "pathlib.Path(sys.argv[1]).write_text('ready')\n"
            "time.sleep(60)\n")
    ready = tmp_path / "ready"
    child = subprocess.Popen([sys.executable, "-c", deaf, str(ready)])
    jobs.record("ingest", pid=child.pid, argv=[], log="", home=tmp_path)
    try:
        _until(ready.is_file, "the child is ignoring SIGTERM")
        assert jobs.stop("ingest", home=tmp_path, wait=1.0) == 1
        said = capsys.readouterr().out
        assert "had not ended after 1s" in said
        assert (tmp_path / "ingest.json").exists(), "the record stays while it is still ending"
        assert jobs.alive("ingest", home=tmp_path) == child.pid
    finally:
        child.kill()
        child.wait(timeout=10)


def test_status_lists_every_kind_recorded_under_home(tmp_path, capsys):
    assert jobs.status(home=tmp_path) == 0
    assert "no job is recorded" in capsys.readouterr().out

    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        ended.wait(timeout=10)
        jobs.record("bench", pid=live.pid, argv=["sweep", "--serve", "tiny"],
                    log="bench.log", home=tmp_path)
        jobs.record("ingest", pid=ended.pid, argv=["notes.pdf"], log="ingest.log",
                    home=tmp_path, refuse_if_alive=False)
        assert jobs.status(home=tmp_path) == 0
        said = capsys.readouterr().out
        assert f"bench: running (pid {live.pid})" in said
        assert f"ingest: ended (pid {ended.pid})" in said
        assert "sweep --serve tiny" in said and "bench.log" in said
    finally:
        live.kill()
        live.wait(timeout=10)


@pytest.mark.slow
def test_detach_starts_a_real_child_in_its_own_session_and_stop_ends_it(
        tmp_path, capsys, monkeypatch):
    """The one launcher, driven: a module run detached writes its header, keeps running
    when this process would not, is recorded for `status`, and `stop` ends it."""
    module = tmp_path / "sleeper" / "__init__.py"
    module.parent.mkdir()
    (module.parent / "__main__.py").write_text(
        "import sys, time\nprint('awake', flush=True)\ntime.sleep(120)\n")
    module.write_text("")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    log = tmp_path / "logs" / "sleeper.log"
    ran = jobs.detach("sleeper", ["--quietly"], log=log, lines=["commit: 0f1e2d3"],
                      kind="sleeper", home=tmp_path)
    try:
        assert ran.pid > 0 and ran.log == log
        assert ran.command[1:] == ("-m", "sleeper", "--quietly")
        header = log.read_text().splitlines()
        assert header[:3] == ["argv: --quietly", f"started: {ran.started}", "commit: 0f1e2d3"]
        assert os.getsid(ran.pid) == ran.pid, "a session of its own, owned by no terminal"
        assert jobs.alive("sleeper", home=tmp_path) == ran.pid

        _until(lambda: "awake" in log.read_text(), "the child never wrote to the log")
        assert jobs.status(home=tmp_path) == 0
        assert f"sleeper: running (pid {ran.pid})" in capsys.readouterr().out

        assert jobs.stop("sleeper", home=tmp_path, wait=10.0) == 0
        assert jobs.alive("sleeper", home=tmp_path) == 0
        assert not (tmp_path / "sleeper.json").exists()
    finally:
        with contextlib.suppress(OSError):
            os.kill(ran.pid, signal.SIGKILL)


def test_detach_without_a_kind_writes_no_record(tmp_path, monkeypatch):
    """`mcp.detached` and the fleet daemon keep records of their own; `status` is not theirs."""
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
    assert list(tmp_path.glob("*.json")) == [], "no record without a kind"
    assert jobs.status(home=tmp_path) == 0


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
        result = jobs.detach('poolhouse.jobs', ['--help'], log=tmp_path / 'source.log', same_interpreter=True)
        assert children[0].wait(timeout=10) == 0
        assert result.command[:4] == (sys.executable, '-B', '-u', '-m')
        assert observed[0]['PYTHONPATH'] == str(source / 'src')
        assert 'usage: poolhouse jobs' in result.log.read_text()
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


def test_a_hostile_check_argument_is_one_argv_item_and_never_reaches_a_shell(tmp_path):
    planted = tmp_path / "planted"
    hostile = f"x; touch {planted}; $(touch {planted}) `touch {planted}`"
    script = "import sys; sys.exit(0 if sys.argv[1].startswith('x;') else 9)"
    job = _job(tmp_path, check=jobs.Check(command=(sys.executable, "-c", script, hostile)))
    assert jobs.finish(jobs.begin(job), "done").outcome == "done", "the whole text arrived as one argument"
    assert not planted.exists(), "no shell ever read it"
    missing = _job(tmp_path, check=jobs.Check(command=(str(tmp_path / "no-such-program"),)))
    run = jobs.finish(jobs.begin(missing), "done")
    assert run.outcome == "failed" and "could not start" in run.reason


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
