#!/usr/bin/env python3
"""Run tests as an agent's launcher runs them, to show that an agent can run every test it is assigned.

    scripts/agent_job_suite.py [-n WORKERS] [--deadline MINUTES] [FILE...]

A clone of this checkout's commit is the stage; `isolation.test_run.Runs` runs ``poolhouse test all`` on a copy of it inside the fence, and a
run longer than a shell command of a box may take is followed as an agent follows it. The whole output is printed, and the exit status is
the run's. With no file it is the whole suite; the nightly macOS job names a shard's files; an agent names its files. macOS only: the fence is Seatbelt's.
A run that has not ended by ``--deadline`` is ended, with the end of its output printed, and the exit status is ``TIMED_OUT``: a hang then fails
the job with the test it reached and does not ride to the job's limit. The nightly job runs one shard of the files (`scripts/ci_shards.py`) a job.
What an agent's computer holds already (the Rust crates and the node's build) is prepared before, since no run reaches another computer.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import testscope  # noqa: E402

TIMED_OUT = 5
"""The exit status of a run that did not end within its deadline (4 is a refusal, as for ``poolhouse test``)."""
NAME = "agent-suite"
"""What each line this script prints starts with."""
SHOWN = 4000
"""The characters of a going run's output that are printed each time it is asked after."""


def check(stage: Path, words: list[str], deadline: float | None = None) -> int:
    """Run ``poolhouse test all WORDS`` over ``stage`` as an agent's launcher does, print what it printed and return its exit status.

    A run still going after ``deadline`` minutes (a call waits up to nine) is ended and its output's end printed: the status is `TIMED_OUT`."""
    from poolhouse.isolation import test_run

    runs = test_run.Runs(str(stage))
    limit = None if deadline is None else time.monotonic() + deadline * 60
    try:
        result = runs([*test_run.OWN, "all", *words])
        while not result["digest"]:   # still going: ask by the id the launcher gave, as an agent job does
            tail = Path(result["log"]).read_text(encoding="utf-8", errors="replace")[-SHOWN:]
            if limit is not None and time.monotonic() >= limit:
                print(f"{NAME}: the run {runs.went[-1]} did not end within {deadline:g} minutes; it is ended. Its output ends:\n{tail}", flush=True)
                return TIMED_OUT
            print(f"{NAME}: still running; asking for {runs.went[-1]}. Its output ends:\n{tail}", flush=True)
            result = runs([*test_run.OWN, "wait", runs.went[-1]])
        print(Path(result["log"]).read_text(encoding="utf-8", errors="replace"), flush=True)
        return int(result["exit"])
    finally:
        runs.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-n", "--workers", type=int, default=0, help="xdist worker ceiling, as for poolhouse test")
    parser.add_argument("--deadline", type=float, default=None, help="minutes after which a run that has not ended is ended (exit status 5)")
    parser.add_argument("files", nargs="*", help="test files; none is the whole suite")
    args = parser.parse_args(argv)
    if refusal := testscope.tier_refusal(["all", *args.files], ROOT):
        print(f"{NAME}: {refusal}", file=sys.stderr)
        return 4
    if sys.platform != "darwin":
        print(f"{NAME}: an agent's runs are fenced on macOS only, so there is nothing to show here", file=sys.stderr)
        return 4
    with tempfile.TemporaryDirectory(prefix="poolhouse-job-suite-") as made:
        stage = Path(made) / "stage"
        subprocess.run(["git", "clone", "--quiet", str(ROOT), str(stage)], check=True, timeout=600)
        os.environ["POOLHOUSE_HOME"] = str(Path(made) / "launcher")   # the launcher's state: never the account's
        return check(stage, [*(["-n", str(args.workers)] if args.workers else []), *args.files], args.deadline)


if __name__ == "__main__":
    raise SystemExit(main())
