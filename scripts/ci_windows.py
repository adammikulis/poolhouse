#!/usr/bin/env python3
"""Whether a pull request into development can affect the ``windows`` job of ``ci.yml``.

The job starts and reports on every run. Its steps are left out only when every changed path is named by ``SAFE`` and not
by ``READS``; anything else, and any error, runs them. CI runs the base commit's copy of this file over the base
commit's tree, so a pull request does not change the rule that judges it.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

SAFE = (
    r"docs/.+",
    r"(AGENTS|CLAUDE|HANDOFF|CHANGELOG|CODE_OF_CONDUCT|CONTRIBUTING|SECURITY)\.md",   # README and the licence files go in the wheel
    r"\.claude/.+",
    r"tests/(test_[^/]+\.py|README\.md|ci-durations\.json)",
    r"scripts/(affected|affected_rules|ci_shards)\.py",                                 # which tests a run takes
)
"""The only paths a change may hold and still be left out."""
READS = (
    "tests/test_node_windows.py", "tests/test_confinement_windows.py", "tests/test_windows_launcher_acl.py",
    "tests/test_setup_project_windows.py", "tests/test_hangup.py",
    "docs/limits.md",
)
"""The paths ``SAFE`` names that the job reads all the same: the test files its steps name and the documents the crate's tests open.
tests/test_ci_windows.py holds the list true."""
REGULAR = {"000000", "100644", "100755"}
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)


def portable(path: str) -> bool:
    """Whether Windows can check ``path`` out."""
    return len(path) < 200 and all(re.fullmatch(r"[\w.+-]+", part, re.ASCII) and not part.endswith(".")
                                   and not RESERVED.fullmatch(part) for part in path.split("/"))


def changed(repo: Path) -> list[tuple[str, str, list[str]]]:
    """``(status, mode, paths)`` of each change the checked-out merge commit makes to its base; a rename holds both paths."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout.decode("utf-8")

    if len(git("rev-list", "--parents", "-n", "1", "HEAD").split()) != 3:
        raise ValueError("HEAD is not the merge of the pull request into its base")
    fields = iter(git("diff", "--raw", "-z", "-M", "--ignore-submodules=none", "HEAD^1", "HEAD").split("\0"))
    found = []
    for head in fields:
        if not head:
            continue
        _, mode, _, _, status = head.lstrip(":").split(" ")
        found.append((status[0], mode, [next(fields) for _ in range(2 if status[0] in "RC" else 1)]))
    return found


def decide(event: str, base: str, repo: Path) -> tuple[bool, str]:
    """``(run, why)``: whether the job runs in full for the merge commit checked out at ``repo``. A path is written with ``repr``,
    so a line break in a name cannot start a workflow command in the log."""
    if event != "pull_request":
        return True, f"the event is {event!r}, not a pull request"
    if base == "main" or not base.endswith("dev"):
        return True, f"the pull request is into {base!r}, not a development branch"
    changes = changed(repo)
    if not changes:
        return True, "the diff is empty"
    reads = {path.casefold() for path in READS}   # Windows holds two spellings of a name in one file
    for status, mode, paths in changes:
        for path in paths:
            if status not in "AMRC":
                return True, f"{path!r}: status {status} (deleted or changed in kind)"
            if mode not in REGULAR:
                return True, f"{path!r}: mode {mode} is not a regular file"
            if path.casefold() in reads:
                return True, f"{path!r}: the job reads it"
            if not portable(path) or not any(re.fullmatch(pattern, path) for pattern in SAFE):
                return True, f"{path!r}: not in the list of what is safe to leave out"
    return False, "every changed path is safe to leave out: " + ", ".join(repr(path) for _, _, paths in changes for path in paths)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--event", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        run, why = decide(args.event, args.base, args.repo)
    except Exception as exc:  # noqa: BLE001 - whatever goes wrong here, the job runs
        run, why = True, f"the rule failed: {exc!r}"
    print(f"windows job {'runs in full' if run else 'is left out'}: {why}")
    if not run and (output := os.environ.get("GITHUB_OUTPUT")):
        with Path(output).open("a", encoding="utf-8") as sink:
            sink.write("run=false\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
