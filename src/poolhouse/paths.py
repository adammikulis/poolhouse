"""Where a path sits, for the files that must not land in the wrong place.

An export that holds real names -- a bench run, an alias file, anything read out of a
live community -- must never be written where a commit could pick it up. The question
every such writer asks is the same one: is this destination inside a repository?
"""

from __future__ import annotations

import sys
from pathlib import Path

import poolhouse
from poolhouse.home import expand

SNAPSHOT_COMMIT = "snapshot-commit"
"""The file of a copy of the package that is no checkout (a scheduled run's), naming the commit it was taken from: what
`poolhouse.bench` stamps on the results measured with the copy."""
BENCH_RECEIPT_ENV = "POOLHOUSE_BENCH_RECEIPT"
"""When set, a file that gets one line for each run the bench keeps: its label, its rows and how many of them are usable. A
job with a schedule reads it before it acts on what a step measured."""


def repo_root(path: str | Path) -> Path | None:
    """The git working tree `path` sits in -- the nearest ancestor holding `.git` -- or None.

    `.git` may be a directory or a file (a worktree or submodule keeps a file pointing at
    the real one), and both count. The path is resolved first, so a symlink into a
    repository is inside it. A path that does not exist yet is judged by its nearest
    existing ancestor, which is what matters for a file about to be written. Named in a
    refusal so the person can see which repository they were about to write into.
    """
    where = expand(path).resolve()
    while not where.exists() and where.parent != where:
        where = where.parent
    for parent in (where, *where.parents):
        if (parent / ".git").exists():
            return parent
    return None


def inside_a_repo(path: str | Path) -> bool:
    """Whether `path` sits inside a git working tree.

    For a destination that must not be committed: refuse it when this is true. The
    reasoning is `repo_root`'s; this is the yes-or-no most callers want.
    """
    return repo_root(path) is not None


def source_checkout() -> Path | None:
    """Return the imported package's unmarked source checkout, or None."""
    package = Path(poolhouse.__file__).resolve().parent
    root = package.parent.parent
    immutable = package / 'fleet'
    if (not getattr(sys, 'frozen', False)
            and package == root / 'src' / 'poolhouse' and (root / '.git').exists()
            and not any((immutable / name).exists() or (immutable / name).is_symlink()
                        for name in ('built-from', 'compute-artifact.json'))):
        return root
    return None
