"""Decide whether an update may omit a change to documentation and tests alone, which builds nothing."""

from __future__ import annotations

from pathlib import Path

from poolhouse import runtime_git


def _documentation(path: str, mode: str) -> bool:
    """Whether a runtime built without this file would be the same: tests, and unexecutable documentation."""
    parts = path.split("/")
    if parts[0] in ("tests", "app") and "tests" in parts[:-1]:
        return True
    return mode == "100644" and (parts[0] in ("docs", ".claude", ".github") or (len(parts) == 1 and path.endswith(".md")))


def _tree(checkout: Path, commit: str) -> list[tuple[str, str, str]]:
    if not runtime_git.COMMIT.fullmatch(commit) or runtime_git.git(checkout, "cat-file", "-t", commit) != "commit":
        raise ValueError("documentation comparison requires a full source commit")
    records = runtime_git.git(checkout, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0")
    found, paths = [], set()
    for record in records:
        if not record:
            continue
        header, path = record.split("\t", 1)
        mode, kind, identifier = header.split(" ")
        if (mode not in {"100644", "100755"} or kind != "blob" or not runtime_git.COMMIT.fullmatch(identifier)
                or path in paths or path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/"))):
            raise ValueError("runtime source has an unsupported tree record")
        paths.add(path)
        found.append((record, path, mode))
    return found


def documentation_only(checkout: Path, previous: str, wanted: str) -> bool:
    """Whether only documentation and tests changed since the actual selected build."""
    try:
        if (not runtime_git.COMMIT.fullmatch(previous) or not runtime_git.COMMIT.fullmatch(wanted)
                or runtime_git.git(checkout, "merge-base", previous, wanted) != previous):
            return False
        before, after = _tree(checkout, previous), _tree(checkout, wanted)
        def retained(records):
            return [record for record, path, mode in records if not _documentation(path, mode)]
        return before != after and retained(before) == retained(after)
    except (runtime_git.DeployError, OSError, ValueError, TypeError, AttributeError):
        return False
