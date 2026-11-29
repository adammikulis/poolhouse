"""Select all tests reached by a checkout's changes, without a shared parse cache."""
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
    names, gone, start = changes(root, base)
    if not names:
        return [], {}
    picked = affected.select(root, names, gone, base=start, depth=None, use_memo=False)
    if picked.unmapped:
        raise ValueError('No complete test selection for: ' + ', '.join(sorted(picked.unmapped)))
    files = set(picked.files)
    if gone or any(name.endswith(('.py', '.rs')) for name in names):
        files.update('tests/' + name for name in affected.GUARDS if (root / 'tests' / name).is_file())
    return sorted(files), picked.why
