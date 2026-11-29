#!/usr/bin/env python3
"""Run tests as a delegate's launcher runs them, to show that a delegate can run every test it is assigned.

    scripts/delegate_suite.py [-n WORKERS] [FILE...]

A clone of this checkout's commit is the stage; `isolation.test_run.Runs` runs ``scripts/test all`` on a copy of it inside the fence, and a
run longer than a shell command of a box may take is followed as a delegate follows it. The whole output is printed, and the exit status is
the run's. With no file it is the whole suite, which the nightly macOS job runs; an agent names files. macOS only: the fence is Seatbelt's.
What a delegate's computer holds already (the Rust crates and the node's build) is prepared before, since no run reaches another computer.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import testscope  # noqa: E402


def check(stage: Path, words: list[str]) -> int:
    """Run ``scripts/test all WORDS`` over ``stage`` as a delegate's launcher does, print what it printed and return its exit status."""
    from poolhouse.isolation import test_run

    runs = test_run.Runs(str(stage))
    try:
        result = runs([test_run.ENTRY, "all", *words])
        while not result["digest"]:   # still going: ask by the id the launcher gave, as a delegate does
            print(f"delegate-suite: still running; asking for {runs.went[-1]}", flush=True)
            result = runs([test_run.ENTRY, "wait", runs.went[-1]])
        print(Path(result["log"]).read_text(encoding="utf-8", errors="replace"), flush=True)
        return int(result["exit"])
    finally:
        runs.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-n", "--workers", type=int, default=0, help="xdist worker ceiling, as for scripts/test")
    parser.add_argument("files", nargs="*", help="test files; none is the whole suite")
    args = parser.parse_args(argv)
    if refusal := testscope.tier_refusal("all", args.files, ROOT):
        print(f"delegate-suite: {refusal}", file=sys.stderr)
        return 4
    if sys.platform != "darwin":
        print("delegate-suite: a delegate's runs are fenced on macOS only, so there is nothing to show here", file=sys.stderr)
        return 4
    with tempfile.TemporaryDirectory(prefix="poolhouse-delegate-suite-") as made:
        stage = Path(made) / "stage"
        subprocess.run(["git", "clone", "--quiet", str(ROOT), str(stage)], check=True, timeout=600)
        os.environ["POOLHOUSE_HOME"] = str(Path(made) / "launcher")   # the launcher's state: never the account's
        return check(stage, [*(["-n", str(args.workers)] if args.workers else []), *args.files])


if __name__ == "__main__":
    raise SystemExit(main())
