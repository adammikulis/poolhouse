#!/usr/bin/env python3
"""Whether a pull request into development can affect the ``windows`` job of ``ci.yml``.

The job starts and reports on every run. Its steps are left out only when every changed path is named by ``SAFE`` and is not
something the job reads; anything else, and any error, runs them. CI runs the base commit's copy of this file over the base
commit's tree, so a pull request does not change the rule that judges it.
"""
from __future__ import annotations

import argparse
import ast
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
"""The only paths a change may hold and still be left out; a path the job reads is taken back out by :func:`used`."""
IMPORT_ROOTS = ("", "tests", "scripts", "scripts/hooks")
REGULAR = {"000000", "100644", "100755"}
RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.IGNORECASE)


def job_tests(root: Path) -> list[str]:
    """The test files the steps of the ``windows`` job name."""
    text = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    block = re.search(r"(?ms)^  windows:\n(.*?)(?=^  [\w-]+:\n|\Z)", text)
    names = sorted(set(re.findall(r"tests/test_\w+\.py", block[1]))) if block else []
    if not names:
        raise ValueError("ci.yml names no test file in the windows job")
    return names


def _statements(tree: ast.AST, functions: bool):
    """Every node of ``tree``, leaving out what only a call runs where ``functions`` is false."""
    for child in ast.iter_child_nodes(tree):
        if functions or not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child
            yield from _statements(child, functions)


def _imported(root: Path, name: str) -> list[str]:
    """The files of ``tests/`` and ``scripts/`` that importing the module ``name`` may load."""
    found = []
    for base in IMPORT_ROOTS:
        where = root.joinpath(base, *name.split("."))
        found += [each.relative_to(root).as_posix() for each in (where.with_suffix(".py"), where / "__init__.py") if each.is_file()]
    return found


def used(root: Path) -> set[str]:
    """What the job reads that ``SAFE`` could otherwise name: its test files, ``conftest.py``, what they import, and the
    documents the crate's tests open.

    A fixture runs inside a function, so every import of a file under ``tests/`` counts. A script counts by what it imports
    when it is loaded: the job runs pytest itself and never ``poolhouse test``, whose functions import the selection scripts.
    """
    seen: set[str] = set()
    todo = ["tests/conftest.py", *job_tests(root)]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        tree = ast.parse((root / path).read_text(encoding="utf-8"))
        for node in _statements(tree, not path.startswith("scripts/")):
            if isinstance(node, ast.Import):
                names = [each.name for each in node.names]
            elif isinstance(node, ast.ImportFrom):
                above = Path(path).parents[node.level - 1].parts if node.level else ()
                module = ".".join([*above, *([node.module] if node.module else [])])
                names = [module, *(f"{module}.{each.name}" for each in node.names)]
            else:
                continue
            todo += [each for name in names for each in _imported(root, name)]
    for source in (root / "app").rglob("*.rs"):
        seen.update(re.findall(r"\.\./(docs/[\w./-]+)", source.read_text(encoding="utf-8")))
    return seen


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


def decide(event: str, base: str, repo: Path, rules: Path) -> tuple[bool, str]:
    """``(run, why)``: whether the job runs in full. ``repo`` is the merge commit under test and ``rules`` the base commit's tree."""
    if event != "pull_request":
        return True, f"the event is {event!r}, not a pull request"
    if base == "main" or not base.endswith("dev"):
        return True, f"the pull request is into {base!r}, not a development branch"
    changes = changed(repo)
    if not changes:
        return True, "the diff is empty"
    reads = used(rules)
    for status, mode, paths in changes:
        for path in paths:
            if status not in "AMRC":
                return True, f"{path}: status {status} (deleted or changed in kind)"
            if mode not in REGULAR:
                return True, f"{path}: mode {mode} is not a regular file"
            if path in reads:
                return True, f"{path}: the job reads it"
            if not portable(path) or not any(re.fullmatch(pattern, path) for pattern in SAFE):
                return True, f"{path}: not in the list of what is safe to leave out"
    return False, "every changed path is safe to leave out: " + ", ".join(path for _, _, paths in changes for path in paths)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--event", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        run, why = decide(args.event, args.base, args.repo, Path(__file__).resolve().parents[1])
    except Exception as exc:  # noqa: BLE001 - whatever goes wrong here, the job runs
        run, why = True, f"the rule failed: {type(exc).__name__}: {exc}"
    print(f"windows job {'runs in full' if run else 'is left out'}: {why}")
    if not run and (output := os.environ.get("GITHUB_OUTPUT")):
        with Path(output).open("a", encoding="utf-8") as sink:
            sink.write("run=false\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
