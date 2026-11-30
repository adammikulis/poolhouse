"""Find checkout changes before falling back to the full test tier."""
from pathlib import Path

import affected
import testprocess


def _paths(root: Path, *args: str) -> set[str]:
    done = testprocess.run(["git", *args, "-z"], cwd=root)
    if done.returncode:
        raise RuntimeError(f"git {args[0]}: {done.stderr.strip()}")
    return set(filter(None, done.stdout.split("\0")))


def changes(root: Path, base: str):
    """Diff the merge base, including the index, working tree and untracked paths."""
    start = affected.lines(root, 'merge-base', base, 'HEAD')[0]
    names = _paths(root, 'diff', '--name-only', '--no-renames', start)
    names.update(_paths(root, 'diff', '--cached', '--name-only', '--no-renames', start))
    names.update(_paths(root, 'diff', '--name-only', '--no-renames', start, 'HEAD'))
    names.update(_paths(root, 'ls-files', '--others', '--exclude-standard'))
    return sorted(names), frozenset(name for name in names if not (root / name).exists()), start


def choice(root: Path, base: str):
    """Return a full-tier fallback for changes, because static coverage is not provable."""
    names, _, _ = changes(root, base)
    return (None, {}) if names else ([], {})
