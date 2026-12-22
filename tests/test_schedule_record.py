"""A job with a schedule is a job of the one store: its state is read off its runs, and what each run came to is a run."""

from __future__ import annotations

import time

import pytest

from poolhouse import jobs, schedule_record as record


def kept(every: float = 0.0) -> record.Record:
    now = time.time()
    side = {"steps": [{"n": 1, "kind": "check", "words": "check host-runtime"}],
            "by": {"who": "user tester pid 1", "board": "", "agent": "", "cwd": "/"}, "code": {}, "pins": {}}
    return record.create(side, name="kept", times=(now + 3600, now + 7200, every))


def stored(job: record.Record) -> tuple[jobs.Job, list[jobs.Run]]:
    found = jobs.load(job.id, home=record.root())
    return found, jobs.runs(found)


def test_a_job_with_a_schedule_is_a_job_whose_schedule_is_its_times_and_that_has_not_run():
    job = kept(every=3600.0)
    found, runs = stored(job)
    assert found.kind == "sequence" and found.requester == "user tester pid 1" and found.name == "kept"
    assert found.schedule == f"at={job.at!r} latest={job.latest!r} every=3600.0"
    assert found.steps == (("check host-runtime",),)
    assert runs == [] and record.load(job.id).state == "waiting"
    assert (record.load(job.id).at, record.load(job.id).every) == (job.at, 3600.0)


def test_cancelling_a_waiting_job_is_a_stopped_run_and_it_stays_stopped():
    job = kept(every=3600.0)
    record.cancel(job.id, "user tester")
    runs = stored(job)[1]
    assert [(run.number, run.outcome) for run in runs] == [(1, "stopped")] and runs[0].reason == "cancelled by user tester"
    again = record.load(job.id)
    assert again.state == "stopped" and again.history == () and again.why == "cancelled by user tester"
    record.update(job.id, lambda side: side.update(notice={"sent": 1.0, "error": ""}))
    record.cancel(job.id, "someone else")
    assert record.load(job.id).state == "stopped"
    assert [(run.number, run.outcome) for run in stored(job)[1]] == [(1, "stopped")]


def test_a_run_that_never_started_is_a_failed_run_that_says_it_was_missed():
    job = kept()
    now = time.time()
    jobs.never_ran(job.job, "failed", record.MISSED + "the time passed", due=job.at, now=now)
    [run] = stored(job)[1]
    assert (run.outcome, run.reason, run.steps) == ("failed", "missed: the time passed", ())
    assert record.due(run) == pytest.approx(job.at) and jobs.epoch(run.ended) == pytest.approx(now)
    found = record.load(job.id)
    assert (found.state, found.why) == ("failed", "missed: the time passed")
    shown = record.view(found)
    assert (run.started, found.started, shown["started"]) == ("", 0.0, "") and shown["ended"]


def test_a_job_that_repeats_keeps_each_run_as_a_run_and_is_waiting_again():
    job = kept(every=3600.0)
    run = jobs.begin(job.job, due=job.at)
    jobs.begin_step(run, "check host-runtime")
    assert [(one.number, one.outcome) for one in stored(job)[1]] == [(1, "")] and record.load(job.id).state == "running"
    jobs.end_step(run, "done")
    jobs.finish(run, "done")
    record.reschedule(job.id, job.at + 3600, job.latest + 3600, job.every)
    again = record.load(job.id)
    assert again.state == "waiting" and again.current is None and again.at == pytest.approx(job.at + 3600)
    [past] = record.view(again)["runs"]
    assert (past["n"], past["state"], past["at"], [step["state"] for step in past["steps"]]) == (1, "done", job.at, ["ok"])
    jobs.begin(again.job, due=again.at)
    assert [(one.number, one.outcome) for one in stored(job)[1]] == [(1, "done"), (2, "")]
    assert record.load(job.id).state == "running" and [one.number for one in record.load(job.id).history] == [1]


def test_only_the_newest_runs_are_shown_and_each_run_keeps_its_number():
    job = kept(every=60.0)
    for n in range(record.RUNS + 3):
        jobs.never_ran(job.job, "failed", f"w{n}")
    numbers = [each["n"] for each in record.view(record.load(job.id))["runs"]]
    assert numbers == list(range(4, record.RUNS + 4))
    assert [run.number for run in stored(job)[1]] == list(range(1, record.RUNS + 4))
