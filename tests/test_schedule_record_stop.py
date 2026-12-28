"""A process killed between two writes of a job with a schedule leaves it as its newest run says, and loses neither a cancel nor a result."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from poolhouse import jobs, schedule_record as record

STOPPED = """
import os, sys
from poolhouse import jobs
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
jobs.write_json = armed(jobs.write_json)       # job.json and each run
if scenario == "cancel":
    record.cancel(job, "user tester")
else:
    found = record.load(job)
    jobs.finish(found.current, "done")
    record.reschedule(job, found.at + 3600, found.latest + 3600, found.every)
"""


def kept() -> record.Record:
    now = time.time()
    side = {"steps": [{"n": 1, "kind": "check", "words": "check host-runtime"}],
            "by": {"who": "user tester pid 1", "board": "", "agent": "", "cwd": "/"}, "code": {}, "pins": {}}
    return record.create(side, name="kept", times=(now + 3600, now + 7200, 3600.0))


def killed_at(job: record.Record, scenario: str, stop: int) -> int:
    src = Path(__file__).resolve().parents[1] / "src"
    return subprocess.run([sys.executable, "-c", STOPPED, job.id, scenario, str(stop)], env={**os.environ, "PYTHONPATH": str(src)},
                          check=False).returncode


def written(job: record.Record) -> list[jobs.Run]:
    return jobs.runs(jobs.load(job.id, home=record.root()))


def test_a_process_killed_at_each_write_of_a_cancel_leaves_the_job_cancelled_once_the_run_is_written():
    for stop in range(1, 9):
        job = kept()
        code = killed_at(job, "cancel", stop)
        found = record.load(job.id)
        if any(run.outcome == "stopped" for run in written(job)):
            assert (found.state, found.why) == ("stopped", "cancelled by user tester"), f"killed at write {stop}"
        else:
            assert (found.state, code) == ("waiting", 9), f"killed at write {stop} before the run was written"
        if code == 0:
            assert found.state == "stopped" and stop > 3
            return
    raise AssertionError("the cancel never finished")


def test_a_process_killed_at_each_write_of_the_end_of_a_run_keeps_the_job_repeating_and_its_results():
    for stop in range(1, 9):
        job = kept()
        run = jobs.begin(job.job, due=job.at)
        jobs.begin_step(run, "check host-runtime")
        jobs.end_step(run, "done")
        code = killed_at(job, "repeat", stop)
        found = record.load(job.id)
        assert found.state in ("running", "waiting"), f"killed at write {stop}: the job reads {found.state} and no longer repeats"
        assert [[step["state"] for step in record.results(one)] for one in found.runs] == [["ok"]], f"killed at write {stop}"
        if found.state == "waiting":
            assert [(one.outcome, one.number) for one in found.history] == [("done", 1)]
        if code == 0:
            assert found.state == "waiting" and found.at == job.at + 3600
            return
    raise AssertionError("the end of the run never finished")
