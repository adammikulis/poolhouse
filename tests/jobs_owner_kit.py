"""The detached owner of a job of kind test, as its `_job` command is one, for the tests of the job table that need a job that goes on until it is stopped.

A stop (`Jobs.stop` of the table `poolhouse test` opens) is a request to the owner, which ends its work and records ``stopped``; a stand-in that
only sleeps never answers, and the stop waits out the table's ``ENDS_S``. The owner reads its table from ``JOBS_HOME``, which the test sets (the
folder `Jobs` was given), and finds the job's project in the job's own record.
"""

from __future__ import annotations

from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

OWNER = f'''
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
sys.path.insert(0, {str(SCRIPTS.parent / "src")!r})
import testkind as table

home, job = Path(os.environ["JOBS_HOME"]), sys.argv[2]
jobs = table.Jobs(json.loads((home / job / table.SIDECAR).read_text())["scope"], home)
jobs.mark_running(job, os.getpid())
control = jobs.watch_control(job)
stopped = table.CANCEL_REQUESTED.wait(120)
control.close()
jobs.finish(job, {{"state": "stopped" if stopped else "done", "exit": 130 if stopped else 0, "finished": time.time()}})
'''
"""A job that runs until it is stopped, or for two minutes."""
