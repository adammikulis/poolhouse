#!/usr/bin/env python3
"""Split the test files into shards of about equal recorded time for the CI jobs, and record the times.

    ci_shards.py list --shards N --index I    the test files of shard I (1 to N), one per line
    ci_shards.py summary --shards N           each shard's file count and seconds, and the longest file
    ci_shards.py record --history [FILE]      write tests/ci-durations.json from the per-test history
    ci_shards.py record --junit FILE...       write it from the junit files of a CI run

The division is `poolhouse.fleet.shard_split.split`, the one a split run on the pool's devices uses, from the one durations
file, `tests/ci-durations.json`. The shards are the same on every machine for one tree and one durations file.
"""

from __future__ import annotations

import argparse
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "hooks"))
import find_python

find_python.rerun()

import testhistory  # noqa: E402
import testselectors  # noqa: E402

from poolhouse.fleet import shard_split  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CASE = re.compile(r'<testcase\b[^>]*?\bclassname="([^"]*)"[^>]*?\btime="([^"]+)"')


def collected_files(root: Path = ROOT) -> list[str]:
    """Every test file the shards run, from ``tests/``, sorted, as repository-relative paths.

    A file whose every test is marked ``real_model`` is in no shard: a shard runs without ``--real-model``, so it would deselect all of it,
    and ``poolhouse test`` refuses to be asked for such a file. The ``real-model`` job of ``ci.yml`` names the ones that run on a runner.
    """
    return sorted(p.relative_to(root).as_posix() for p in (root / "tests").rglob("test_*.py")
                  if not any(part.startswith("_generated_") for part in p.relative_to(root).parts)    # running tests make and remove these
                  and not testselectors.marks_every_test_real_model(p))


def shard_files(root: Path, shards: int) -> list[list[str]]:
    """The shards of this tree, balanced by the committed durations: ``shards`` equal targets of one worker."""
    targets = [shard_split.Target(str(i), 1) for i in range(shards)]
    plan = shard_split.split(collected_files(root), targets, shard_split.load(root))
    return [plan[target.name] for target in targets]


def from_history(history: Path, root: Path) -> dict[str, float]:
    """Seconds per test file, summed from the per-test history, for the files that still exist."""
    by_file: dict[str, float] = defaultdict(float)
    for node, entry in testhistory.load(history).items():
        by_file[node.split("::", 1)[0]] += testhistory.seconds(entry)
    return {name: seconds for name, seconds in by_file.items() if (root / name).is_file()}


def module_file(classname: str, root: Path) -> str | None:
    """The test file a junit ``classname`` (``tests.pool_check.test_x.TestY``) names."""
    parts = classname.split(".")
    for length in range(len(parts), 0, -1):
        candidate = "/".join(parts[:length]) + ".py"
        if (root / candidate).is_file():
            return candidate
    return None


def from_junit(paths: Sequence[Path], root: Path) -> dict[str, float]:
    """Seconds per test file, the mean over the junit files that ran it."""
    runs: dict[str, list[float]] = defaultdict(list)
    for path in paths:
        sums: dict[str, float] = defaultdict(float)
        for classname, taken in CASE.findall(path.read_text(encoding="utf-8")):
            name = module_file(classname, root)
            if name:
                sums[name] += float(taken)
        for name, seconds in sums.items():
            runs[name].append(seconds)
    return {name: statistics.fmean(values) for name, values in runs.items()}


def summary(root: Path, shards: int) -> str:
    """Each shard's file count and seconds, and the longest file."""
    files = collected_files(root)
    seconds = shard_split.weights(files, shard_split.load(root))
    lines = [f"shard {i}: {len(group)} files, {sum(seconds[n] for n in group):.0f} s"
             for i, group in enumerate(shard_files(root, shards), 1)]
    longest = max(files, key=lambda n: seconds[n], default="")
    return "\n".join([*lines, f"longest file: {longest} {seconds.get(longest, 0.0):.0f} s"])


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("list", "summary"):
        one = sub.add_parser(name)
        one.add_argument("--shards", type=int, required=True)
        if name == "list":
            one.add_argument("--index", type=int, required=True, help="1 to --shards")
    record = sub.add_parser("record")
    source = record.add_mutually_exclusive_group(required=True)
    source.add_argument("--history", nargs="?", const="", metavar="FILE",
                        help="the per-test history; this repository's when no file is named")
    source.add_argument("--junit", nargs="+", type=Path, metavar="FILE")
    args = ap.parse_args(argv)
    if args.command == "record":
        if args.history is None:
            found = from_junit(args.junit, root)
        else:
            found = from_history(Path(args.history) if args.history else testhistory.history_path(root), root)
        shard_split.write(root, found)
        print(f"{len(found)} files recorded in {shard_split.DURATIONS}")
        return 0
    if args.shards < 1 or (args.command == "list" and not 1 <= args.index <= args.shards):
        ap.error("--index runs from 1 to --shards")
    if args.command == "summary":
        print(summary(root, args.shards))
    else:
        print("\n".join(shard_files(root, args.shards)[args.index - 1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
