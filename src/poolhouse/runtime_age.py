"""Whether a process began before the selected runtime was verified, and so still runs older code.

`poolhouse runtime ensure` switches what the next start runs and signals nothing, because a store writer is never killed. The
broker asks this of itself (every look for new servers) and `ensure` asks it of the broker and of the node's supervisor, and `runtime
status` names every process of an older runtime (`poolhouse.strays`): all of them act on the one answer, `older`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

import psutil

from poolhouse import runtime
from poolhouse.files import read_json

__all__ = ["MARK", "is_older", "older", "tree_of", "verified_at"]

MARK = "verified.json"
"""The file in a runtime prefix that records when it passed its smoke."""
SLACK_S = 5.0
"""A process that started within this long of the verification is not older than it."""
COMMIT = re.compile(r"[0-9a-f]{40}")
"""A runtime's folder in the runtimes directory: ``<runtimes>/<commit>/<name>`` is one tree."""


def verified_at(prefix: Path) -> float:
    """When a prefix passed its smoke, or 0.0 when it never did."""
    row = read_json(prefix / MARK, {})
    value = row.get("verified_at") if isinstance(row, dict) else None
    return float(value) if isinstance(value, (int, float)) else 0.0


def tree_of(argv: Sequence[str], prefix: Path) -> Path | None:
    """The runtime tree the program of ``argv`` runs from, among the trees beside ``prefix`` (a tree of the runtimes directory it is in), or
    None when it runs from none: the source checkout, a system interpreter."""
    if not argv:
        return None
    root = os.path.normcase(str(prefix.parent.parent)) + os.sep
    program = os.path.normcase(argv[0])
    if not program.startswith(root):
        return None
    commit, _, rest = program[len(root):].partition(os.sep)
    name, below, _ = rest.partition(os.sep)
    if not COMMIT.fullmatch(commit) or not name or not below:
        return None
    return Path(argv[0][: len(root) + len(commit) + 1 + len(name)])


def older(argv: Sequence[str], started: float, prefix: Path, verified: float | None = None) -> bool:
    """Whether the process with command line ``argv`` that began at ``started`` (epoch seconds) runs older code than the runtime ``prefix``:
    it began before that runtime was verified (``verified``, when the caller has the mark already) and it runs from the tree of another
    runtime. A process that runs from none (the source checkout) is never older, and nor is one of an unverified runtime.

    A host that replaced itself with `execve` keeps its start time but its command line names the selected runtime's interpreter, so it
    is not older.
    """
    mark = verified_at(prefix) if verified is None else verified
    if mark <= 0 or started + SLACK_S >= mark:
        return False
    tree = tree_of(argv, prefix)
    return tree is not None and os.path.realpath(tree) != os.path.realpath(prefix)


def is_older(pid: int | None = None) -> bool:
    """Whether the process ``pid`` (this one by default) runs code older than the selected runtime (`older`). `False` when no runtime is
    selected, and for a process that cannot be read."""
    prefix = runtime.selection_prefix()
    if prefix is None:
        return False
    try:
        one = psutil.Process(pid)
        return older(tuple(one.cmdline()), one.create_time(), prefix)
    except (psutil.Error, OSError):
        return False
