"""A process killed between two writes of a job with a schedule leaves it as its newest run says, and loses neither a cancel nor a result."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from poolhouse import jobs as runner, schedule_record as record

STOPPED = """
import os, sys, time
from poolhouse import jobs as runner
from poolhouse import schedule_record as record

job, scenario, stop = sys.argv[1], sys.argv[2], int(sys.argv[3])
writes = [0]

def armed(real):
    def write(*args, **kwargs):
        writes[0] += 1
        if writes[0] == stop:
            os._exit(9)   # the process is killed where the write would have been
        return real(*args, **kwargs)
    return write

record.write_json = armed(record.write_json)   # schedule.json
runner.write_json = armed(runner.write_json)   # job.json and each run
now = time.time()
if scenario == "cancel":
    record.cancel(job, "user tester")
elif scenario == "missed":
    record.update(job, lambda found: found.update(state="missed", why="the time passed", ended=now))
else:
    def ran(found):
        past = {"at": found["at"], "started": found["started"], "ended": now, "state": "done", "why": "", "results": found["results"]}
        found.update(runs=[*found["runs"], past], state="waiting", why="", at=found["at"] + 3600, started=0.0, results={})
    record.update(job, ran)
"""


def kept(**fields) -> dict:
    now = time.time()
    job = {"name": "kept", "at": now + 3600, "latest": now + 7200, "created": now, "steps": [{"n": 1, "kind": "command", "words": "echo hi"}],
           "by": {"who": "user tester pid 1", "board": "", "agent": "", "cwd": "/"}, "code": {}, "pins": {}, "child": None, **fields}
    return record.create(job)


def killed_at(job: dict, scenario: str, stop: int) -> int:
    src = Path(__file__).resolve().parents[1] / "src"
    return subprocess.run([sys.executable, "-c", STOPPED, job["id"], scenario, str(stop)], env={**os.environ, "PYTHONPATH": str(src)},
                          check=False).returncode


def written(job: dict) -> list[runner.Run]:
    return runner.runs(runner.load(job["id"], home=record.root()))


def test_a_process_killed_at_each_write_of_a_cancel_leaves_the_job_cancelled_once_the_decision_is_written():
    for stop in range(1, 9):
        job = kept(every=3600.0)
        code = killed_at(job, "cancel", stop)
        found = record.load(job["id"])
        if any(run.outcome == "stopped" for run in written(job)):
            assert found["state"] == "cancelled", f"killed at write {stop}: the job reads {found['state']} though its run was stopped"
            assert found["why"] == "cancelled by user tester"
        else:
            assert (found["state"], code) == ("waiting", 9), f"killed at write {stop} before any write"
        if code == 0:
            assert found["state"] == "cancelled" and stop > 3
            return
    raise AssertionError("the cancel never finished")


def test_a_process_killed_at_each_write_of_a_miss_leaves_the_job_missed_once_the_decision_is_written():
    for stop in range(1, 9):
        job = kept()
        code = killed_at(job, "missed", stop)
        found = record.load(job["id"])
        if any(run.outcome == "failed" for run in written(job)):
            assert (found["state"], found["why"]) == ("missed", "the time passed"), f"killed at write {stop}"
        else:
            assert (found["state"], code) == ("waiting", 9)
        if code == 0:
            assert found["state"] == "missed"
            return
    raise AssertionError("the miss never finished")


def test_a_process_killed_at_each_write_of_the_end_of_a_run_keeps_the_job_repeating_and_its_results():
    ok = {"1": {"state": "ok", "seconds": 1, "why": ""}}
    for stop in range(1, 9):
        job = kept(every=3600.0)
        record.update(job["id"], lambda found: found.update(state="running", started=time.time(), results=ok))
        code = killed_at(job, "repeat", stop)
        found = record.load(job["id"])
        assert found["state"] in ("running", "waiting"), f"killed at write {stop}: the job reads {found['state']} and no longer repeats"
        seen = [found["results"], *(each.get("results") for each in found["runs"])]
        assert ok in seen, f"killed at write {stop}: the results of the run are in neither the record nor its past runs"
        if found["state"] == "waiting":
            assert [(each["state"], each["n"]) for each in found["runs"]] == [("done", 1)]
        if code == 0:
            assert found["state"] == "waiting" and found["at"] == job["at"] + 3600
            return
    raise AssertionError("the end of the run never finished")
