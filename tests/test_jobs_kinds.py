"""The kinds `sequence` and `check`, and a run's steps -- real processes in the isolated state root, never ``~/.poolhouse``."""

from __future__ import annotations

import json
import sys
import time

import pytest

from poolhouse import jobs, procscan
from poolhouse.cli import main as poolhouse


def _py(code: str, *argv: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code, *argv)


def _appends(path, word: str, code: int = 0) -> tuple[str, ...]:
    """A step that appends ``word`` to ``path`` and exits ``code``."""
    return _py("import pathlib, sys\nwith open(sys.argv[1], 'a') as f: f.write(sys.argv[2] + '\\n')\nsys.exit(int(sys.argv[3]))",
               str(path), word, str(code))


def _until(ready, what, seconds=30.0):
    deadline = time.time() + seconds
    while not ready():
        assert time.time() < deadline, f"timed out waiting until {what}"
        time.sleep(0.02)


def test_a_sequence_runs_its_steps_one_after_another_and_keeps_each_as_a_step_of_the_run(tmp_path):
    seen = tmp_path / "seen"
    job = jobs.save(jobs.Job(kind="sequence", home=tmp_path, steps=(_appends(seen, "one"), _appends(seen, "two"), _appends(seen, "three"))))
    run = jobs.play(job)
    assert seen.read_text().split() == ["one", "two", "three"]
    assert (run.number, run.outcome, run.reason) == (1, "done", "")
    assert [(step.outcome, step.reason) for step in run.steps] == [("done", "")] * 3 and all(step.started and step.ended for step in run.steps)
    on_disk = json.loads((tmp_path / job.id / "runs" / "1.json").read_text())
    assert [step["name"].rsplit(" ", 2)[-2] for step in on_disk["steps"]] == ["one", "two", "three"]
    assert jobs.standing(job) == "done" and len(jobs.listed(home=tmp_path)) == 1, "a step is no job"
    assert "step 3:" in (tmp_path / job.id / "runs" / "1.log").read_text()


def test_the_first_step_that_fails_ends_the_run_failed_and_the_steps_after_it_never_start(tmp_path):
    seen = tmp_path / "seen"
    job = jobs.save(jobs.Job(kind="sequence", home=tmp_path, steps=(_appends(seen, "one"), _appends(seen, "two", 3), _appends(seen, "three"))))
    run = jobs.play(job)
    assert seen.read_text().split() == ["one", "two"]
    assert run.outcome == "failed" and "step 2" in run.reason and "3" in run.reason
    assert [step.outcome for step in run.steps] == ["done", "failed"]
    assert jobs.standing(job) == "failed"
    again = jobs.play(job)
    assert again.number == 2 and seen.read_text().split() == ["one", "two", "one", "two"], "a retry is a new run of the same job"


def test_a_sequence_whose_check_does_not_hold_ends_failed_though_every_step_was_done(tmp_path):
    job = jobs.save(jobs.Job(kind="sequence", home=tmp_path, steps=(_py("pass"),), check=jobs.Check(file=str(tmp_path / "made"))))
    run = jobs.play(job)
    assert run.outcome == "failed" and "check" in run.reason and run.steps[0].outcome == "done"
    (tmp_path / "made").write_text("x")
    assert jobs.play(job).outcome == "done"


def test_a_sequence_without_steps_and_a_check_without_a_check_are_refused(tmp_path):
    with pytest.raises(ValueError, match="no steps"):
        jobs.play(jobs.save(jobs.Job(kind="sequence", home=tmp_path)))
    with pytest.raises(ValueError, match="no check"):
        jobs.play(jobs.save(jobs.Job(kind="check", home=tmp_path)))


def test_a_job_of_kind_check_is_done_when_its_check_holds_and_failed_when_it_does_not(tmp_path):
    marker = tmp_path / "made"
    script = f"import pathlib, sys; sys.exit(0 if pathlib.Path({str(marker)!r}).exists() else 3)"
    job = jobs.save(jobs.Job(kind="check", home=tmp_path, check=jobs.Check(command=_py(script))))
    failed = jobs.play(job)
    assert failed.outcome == "failed" and "exit 3" in failed.reason
    marker.write_text("x")
    held = jobs.play(job)
    assert held.outcome == "done" and held.number == 2
    assert [r.outcome for r in jobs.runs(job)] == ["failed", "done"]


def test_stopping_a_sequence_ends_the_step_in_flight_as_a_group_and_starts_no_other(tmp_path):
    started, after = tmp_path / "started", tmp_path / "after"
    slow = _py("import pathlib, sys, time\npathlib.Path(sys.argv[1]).write_text('x')\ntime.sleep(120)", str(started))
    job = jobs.save(jobs.Job(kind="sequence", steps=(slow, _appends(after, "never"))))
    run = jobs.run_detached(job)
    try:
        _until(started.exists, "the first step is running")
        _until(lambda: jobs.latest(job).pid and jobs.latest(job).steps, "the run names the step in flight")
        running = jobs.latest(job)
        assert running.steps[0].outcome == "" and procscan.alive(running.pid, reap=True)
        stopped = jobs.stop_run(running, reason="asked", grace_s=5)
        assert stopped.outcome == "stopped" and stopped.steps[0].outcome == "stopped"
        _until(lambda: not procscan.alive(running.pid, reap=True), "the step's process has ended")
        time.sleep(0.5)
        assert not after.exists(), "the step after it never started"
        assert jobs.latest(job).outcome == "stopped" and [s.outcome for s in jobs.latest(job).steps] == ["stopped"]
    finally:
        jobs.stop_run(jobs.latest(job), grace_s=1)
    assert run.number == 1


def test_begin_step_and_end_step_keep_the_parts_of_a_run_in_order(tmp_path):
    job = jobs.save(jobs.Job(kind="setup", home=tmp_path))
    run = jobs.begin(job)
    run = jobs.begin_step(run, "runtime")
    with pytest.raises(ValueError, match="has not ended"):
        jobs.begin_step(run, "transfer")
    run = jobs.end_step(run, "done")
    run = jobs.begin_step(run, "transfer")
    with pytest.raises(ValueError, match="not an outcome"):
        jobs.end_step(run, "cancelled")
    ended = jobs.finish(run, "failed", "the network went")
    assert [(s.name, s.outcome) for s in ended.steps] == [("runtime", "done"), ("transfer", "failed")]
    assert ended.steps[1].reason == "the network went", "a step left open ends with its run"
    with pytest.raises(ValueError, match="has ended"):
        jobs.begin_step(ended, "serve")
    assert jobs.runs(job)[0].steps == ended.steps, "what was written is what is read back"


def test_the_command_adds_a_sequence_and_a_check_and_starts_them(capsys, tmp_path):
    seen = tmp_path / "seen"
    assert poolhouse(["job", "add", "--kind", "sequence", "--step", f"{sys.executable} -c \"open({str(seen)!r}, 'a').write('a')\"",
                      "--step", f"{sys.executable} -c \"open({str(seen)!r}, 'a').write('b')\""]) == 0
    said = capsys.readouterr().out
    ident = next(word for word in said.split() if word.startswith("job-"))
    assert poolhouse(["job", "start", ident, "--wait"]) == 0
    assert seen.read_text() == "ab"
    assert jobs.standing(jobs.load(ident)) == "done" and [s.outcome for s in jobs.latest(jobs.load(ident)).steps] == ["done", "done"]
    assert poolhouse(["job", "add", "--kind", "check", "--check", f"{sys.executable} -c \"raise SystemExit(0)\""]) == 0
    check = next(word for word in capsys.readouterr().out.split() if word.startswith("job-"))
    assert poolhouse(["job", "start", check, "--wait"]) == 0
    assert jobs.standing(jobs.load(check)) == "done"


def test_the_command_refuses_a_sequence_without_steps_and_a_check_with_a_command(capsys):
    assert poolhouse(["job", "add", "--kind", "sequence", "--", "echo", "hi"]) != 0
    assert "one --step" in capsys.readouterr().err
    assert poolhouse(["job", "add", "--kind", "check", "--", "echo", "hi"]) != 0
    assert "check alone" in capsys.readouterr().err
    assert jobs.listed() == [], "a refused job is not stored"
