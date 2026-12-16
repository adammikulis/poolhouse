"""The detached owner of a job of `scripts/test`, as its `_job` command is one, for the tests of the job table that need a job that goes on until it is cancelled.

A cancel (`Jobs.cancel` of the table `scripts/test` opens) is a request to the owner, which ends its work and records ``cancelled``; a stand-in that
only sleeps never answers, and the cancel waits out the table's ``ENDS_S``. The owner reads its table from ``JOBS_HOME``, which the test sets (the
folder `Jobs` was given).
"""

from __future__ import annotations

from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

OWNER = f'''
import os, sys, time
from pathlib import Path
sys.path.insert(0, {str(SCRIPTS)!r})
sys.path.insert(0, {str(SCRIPTS.parent / "src")!r})
import testjobs as table
import testreuse_store as storage

jobs = table.Jobs(Path(os.environ["JOBS_HOME"]))
job = sys.argv[2]
me = {{"pid": os.getpid(), "started": storage.process_start(os.getpid())}}
jobs.mark_running(job, me)
control = jobs.watch_control(job)
cancelled = table.CANCEL_REQUESTED.wait(120)
control.close()
jobs.finish(job, {{"state": "cancelled" if cancelled else "done", "exit": 130 if cancelled else 0, "finished": time.time(), **me}})
'''
"""A job that runs until it is cancelled, or for two minutes."""
