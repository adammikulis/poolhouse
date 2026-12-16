"""A scheduled job is a job of the one store with a schedule: its state is read off its runs, and what each run came to is a run."""

from __future__ import annotations

import time

from poolhouse import jobs as runner, schedule_record as record


def kept(**fields) -> dict:
    now = time.time()
    job = {"name": "kept", "at": now + 3600, "latest": now + 7200, "created": now, "steps": [{"n": 1, "kind": "command", "words": "echo hi"}],
           "by": {"who": "user tester pid 1", "board": "", "agent": "", "cwd": "/"}, "code": {}, "pins": {}, "child": None, **fields}
    return record.create(job)


def stored(job: dict) -> tuple[runner.Job, list[runner.Run]]:
    found = runner.load(job["id"], home=record.root())
    return found, runner.runs(found)


def test_a_scheduled_job_is_a_job_whose_schedule_is_its_times_and_that_has_not_run(tmp_path):
    job = kept(every=3600.0)
    found, runs = stored(job)
    assert found.kind == "sequence" and found.requester == "user tester pid 1" and found.name == "kept"
    assert found.schedule == f"at={job['at']!r} latest={job['latest']!r} every=3600.0"
    assert runs == [] and record.load(job["id"])["state"] == "waiting"
    assert (record.load(job["id"])["at"], record.load(job["id"])["every"]) == (job["at"], 3600.0)


def test_cancelling_a_waiting_job_is_a_stopped_run_and_it_stays_cancelled(tmp_path):
    job = kept(every=3600.0)
    record.cancel(job["id"], "user tester")
    runs = stored(job)[1]
    assert [(run.number, run.outcome) for run in runs] == [(1, "stopped")] and runs[0].reason == "cancelled by user tester"
    again = record.load(job["id"])
    assert again["state"] == "cancelled" and again["runs"] == [] and again["why"] == "cancelled by user tester"
    record.update(job["id"], lambda found: found.update(notice={"sent": 1.0, "error": ""}))
    assert record.load(job["id"])["state"] == "cancelled"
    assert [(run.number, run.outcome) for run in stored(job)[1]] == [(1, "stopped")]


def test_a_run_that_never_started_is_a_failed_run_that_reads_back_missed(tmp_path):
    job = kept()
    now = time.time()
    record.update(job["id"], lambda found: found.update(state="missed", why="the time passed", ended=now))
    [run] = stored(job)[1]
    assert (run.outcome, run.reason) == ("failed", "missed: the time passed")
    found = record.load(job["id"])
    assert (found["state"], found["why"], found["ended"]) == ("missed", "the time passed", now)


def test_a_job_that_repeats_keeps_each_run_as_a_run_and_is_waiting_again(tmp_path):
    job = kept(every=3600.0)
    now = time.time()
    record.update(job["id"], lambda found: found.update(state="running", started=now, why=""))
    assert [(run.number, run.outcome) for run in stored(job)[1]] == [(1, "")] and record.load(job["id"])["state"] == "running"

    def ran(found: dict) -> None:
        past = {"at": found["at"], "started": found["started"], "ended": now + 5, "state": "done", "why": "", "results": {"1": {"state": "ok"}}}
        found.update(runs=[*found["runs"], past], state="waiting", why="", at=found["at"] + 3600, started=0.0, results={})

    record.update(job["id"], ran)
    assert [(run.number, run.outcome) for run in stored(job)[1]] == [(1, "done")]
    again = record.load(job["id"])
    assert again["state"] == "waiting" and again["at"] == job["at"] + 3600
    assert [(each["n"], each["state"], each["ended"], each["results"]) for each in again["runs"]] == [(1, "done", now + 5, {"1": {"state": "ok"}})]
    record.update(job["id"], lambda found: found.update(state="running", started=now + 9))
    assert [(run.number, run.outcome) for run in stored(job)[1]] == [(1, "done"), (2, "")]


def test_only_the_newest_runs_are_in_the_record_and_each_run_keeps_its_number(tmp_path):
    job = kept(every=60.0)
    for n in range(record.RUNS + 3):
        record.update(job["id"], lambda found, n=n: found.update(runs=[*found["runs"], {"at": n, "started": n, "ended": n + 1, "state": "failed", "why": f"w{n}"}][-record.RUNS:]))
    numbers = [each["n"] for each in record.load(job["id"])["runs"]]
    assert numbers == list(range(4, record.RUNS + 4))
    assert [run.number for run in stored(job)[1]] == list(range(1, record.RUNS + 4))
