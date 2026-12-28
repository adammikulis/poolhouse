"""Worktrees as git states them: landed (clean, every commit in development), new (clean, no commit of its own yet) or work.

A work tree is never removed automatically. ``close`` removes one tree on a decision and ``sweep``
removes the landed trees nobody has touched for ``MIN_AGE_S`` and no process is working in; a new tree, and a tree
a live agent or claim owns, waits for ``NEW_MIN_AGE_S``. A tree its agent finished (``finish``) goes at once when it is
landed, the harness's lock on it with it, and the processes its tests left are stopped first; in a tree that holds work or that
anything else works in or runs from, no process is signalled. A branch development holds (``branches.development_holds``) is
deleted with its tree.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import tarfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import psutil

from poolhouse import branches, gitstate, leftovers, procscan, runtime_git
from poolhouse.gitstate import Unsaved, git

WORKERS = 8
MIN_AGE_S = 600.0
NEW_MIN_AGE_S = 86400.0
AGENT_LOCK = re.compile(r"^claude agent (agent-[A-Za-z0-9_.-]+) \(")
"""The reason the harness locks a subagent's worktree with: the tree's name, then the pid of the session that started it."""
MARKS = "poolhouse-finished"
CLOSED = {"bundle": "bundled", "abandon": "abandoned"}
MARKERS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
ACTIVITY = ("HEAD", "index", "logs/HEAD")


class Refused(Exception):
    """A removal the tree's state does not allow."""


@dataclass(frozen=True)
class Tree:
    """One entry of ``git worktree list``."""

    path: Path
    branch: str
    head: str
    locked: bool
    stale_lock: bool = False
    harness: bool = False
    """Whether the lock is the one the harness holds on this tree for its own subagent."""


def dead_owner(reason: str) -> bool:
    """Whether a lock reason names a process (``pid N``) that is no longer running."""
    match = re.search(r"\bpid (\d+)", reason)
    return bool(match) and not psutil.pid_exists(int(match.group(1)))


def listing(root: Path | str) -> list[Tree]:
    """Every registered worktree; the first is the primary checkout."""
    found, fields = [], {}
    for line in [*git(root, "worktree", "list", "--porcelain").splitlines(), ""]:
        key, _, value = line.partition(" ")
        if line:
            fields[key] = value
        elif fields:
            stale = "locked" in fields and dead_owner(fields["locked"])
            path = Path(fields["worktree"]).resolve()
            agent = AGENT_LOCK.match(fields.get("locked", ""))
            found.append(Tree(path, fields.get("branch", "").removeprefix("refs/heads/"), fields.get("HEAD", ""),
                              "locked" in fields and not stale, stale, bool(agent) and agent.group(1) == path.name))
            fields = {}
    return found


def dirt(path: Path) -> tuple[list[str], Unsaved]:
    """The unfinished operations and the paths the tree's commit and index do not represent."""
    operations = [m for m in MARKERS if (path / git(path, "rev-parse", "--git-path", m)).exists()]
    return operations, gitstate.unsaved(path)


def removal_content(path: Path) -> str:
    """The tree's HEAD, or Refused when anything in it would be lost by removing it."""
    operations, unsaved = dirt(path)
    if operations:
        raise Refused(f"{path} has an unfinished {operations[0]} operation")
    if unsaved.changed:
        raise Refused(f"{path} has dirty tracked or untracked files; preserve them before cleanup")
    if unsaved.hidden:
        raise Refused(f"{path} has edits its index hides (assume-unchanged or skip-worktree): {unsaved.hidden[:5]}")
    if unsaved.ignored:
        raise Refused(f"{path} contains ignored files requiring preservation: {unsaved.ignored[:5]}")
    return git(path, "rev-parse", "HEAD")


def fresh(path: Path, branch: str) -> bool:
    """Whether the branch (HEAD when detached) has no history beyond its creation: a tree nobody has committed in."""
    return len(git(path, "reflog", "show", "--format=%ct", f"refs/heads/{branch}" if branch else "HEAD").split()) <= 1


def standing(tree: Tree, tip: str, now: float) -> dict:
    """One tree against the development tip: unlanded commits, dirty paths, ahead and behind, age of its newest commit."""
    behind, ahead = (int(x) for x in git(tree.path, "rev-list", "--left-right", "--count", f"{tip}...{tree.head}").split())
    operations, unsaved = dirt(tree.path)
    held, count = branches.unlanded(tree.path, tip, tree.head), len(operations) + unsaved.total
    stamp = int(git(tree.path, "show", "-s", "--format=%ct", tree.head))
    clean = not held and not count
    new = clean and not ahead and fresh(tree.path, tree.branch)
    return {"path": str(tree.path), "branch": tree.branch or "(detached)", "head": tree.head, "locked": tree.locked,
            "harness": tree.harness, "landed": clean and not new, "new": new, "unlanded": held, "dirty": count, "ahead": ahead,
            "behind": behind, "tip_age_d": max(0.0, (now - stamp) / 86400)}


def _read(tree: Tree, tip: str, now: float) -> dict:
    """``standing`` of one tree, or a work row saying why git could not be read there."""
    try:
        return standing(tree, tip, now)
    except (RuntimeError, OSError, ValueError) as error:
        return {"path": str(tree.path), "branch": tree.branch or "(detached)", "head": tree.head, "locked": tree.locked,
                "harness": tree.harness, "landed": False, "new": False, "unlanded": 0, "dirty": 0, "ahead": 0, "behind": 0, "tip_age_d": 0.0,
                "unreadable": str(error)}


def rows(root: Path | str, now: float, target: str = "") -> list[dict]:
    """The standing of every tree other than the primary checkout, against ``target`` or the development branch
    (origin's, else the local one)."""
    found = listing(root)
    tip = target or branches.landed_tip(found[0].path, found[0].head)[1]
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(lambda tree: _read(tree, tip, now), [tree for tree in found[1:] if tree.path.exists()]))


def touched(path: Path) -> float:
    """When the tree's directory, HEAD, index or HEAD log last changed."""
    gitdir = Path(git(path, "rev-parse", "--absolute-git-dir"))
    return max(p.stat().st_mtime for p in (path, *(gitdir / name for name in ACTIVITY)) if p.exists())


def _kept_in(root: Path | str, name: str) -> Path:
    """The folder ``name`` in the repository's git directory, which every worktree shares; it is made."""
    folder = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")) / name
    folder.mkdir(exist_ok=True)
    return folder


def _mark(root: Path | str, path: Path | str) -> Path:
    return _kept_in(root, MARKS) / hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()[:24]


def finish(root: Path | str, path: Path | str, agent: str = "") -> None:
    """Record that ``agent``, working in the tree ``path``, has finished it at the commit it is at."""
    record = {"path": str(Path(path).resolve()), "head": git(path, "rev-parse", "HEAD"), "agent": agent}
    _mark(root, path).write_text(json.dumps(record))


def resume(root: Path | str, path: Path | str) -> None:
    """Forget that the tree ``path`` was finished: an agent works in it again, or it is gone."""
    _mark(root, path).unlink(missing_ok=True)


def finished(root: Path | str) -> dict[str, tuple[float, str]]:
    """The finished trees with when each was finished and by whom; a tree that has another commit since, or is gone, is not
    one."""
    heads, found = {str(tree.path): tree.head for tree in listing(root)}, {}
    for mark in _kept_in(root, MARKS).iterdir():
        try:
            record, when = json.loads(mark.read_text()), mark.stat().st_mtime
            path, head, agent = record["path"], record["head"], str(record.get("agent") or "")
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if path not in heads:
            mark.unlink(missing_ok=True)
        elif heads[path] == head:
            found[path] = (when, agent)
    return found


def remove_build_output(path: Path) -> int:
    """Delete the ignored files of the tree ``path`` that a build or a test run recreates (``gitstate.build_output``) and the
    folders that leaves empty; how many files went."""
    listed = git(path, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", strip=False).split("\0")
    patterns = gitstate.build_output(path)
    names = [name for name in listed if name and gitstate.rebuildable(name, patterns)]
    for name in names:
        (path / name).unlink(missing_ok=True)
    folders = {folder for name in names for folder in Path(name).parents if folder.parts}
    for folder in sorted(folders, key=lambda each: len(each.parts), reverse=True):
        try:
            (path / folder).rmdir()
        except OSError:
            continue    # it holds something else
    return len(names)


def _stem(primary: Path, row: dict) -> Path:
    """The path, in the bundles folder of the repository, that names this tree's saved files; the folder is made."""
    folder = _kept_in(primary, "poolhouse-bundles")
    return folder / (re.sub(r"[^A-Za-z0-9._-]", "_", row["branch"]) + "-" + row["head"][:8])


def bundle(primary: Path, row: dict, tip: str) -> Path:
    """Write the tree's unlanded commits to a bundle and verify that it holds the tip."""
    target = _stem(primary, row).with_suffix(".bundle")
    ref = "refs/poolhouse/bundle/" + row["head"][:12]
    git(primary, "update-ref", ref, row["head"])
    try:
        git(primary, "bundle", "create", str(target), f"{tip}..{ref}")
        git(primary, "bundle", "verify", str(target))
        if row["head"] not in git(primary, "bundle", "list-heads", str(target)):
            raise Refused(f"the bundle {target} does not hold {row['head'][:8]}")
    finally:
        git(primary, "update-ref", "-d", ref)
    return target


def salvage(primary: Path, tree: Path, row: dict) -> list[Path]:
    """Write the tree's uncommitted diff and every changed, untracked, hidden or ignored file to the bundles folder."""
    unsaved = gitstate.unsaved(tree)
    names = [*unsaved.changed, *unsaved.hidden, *unsaved.ignored]
    stem, written = _stem(primary, row), []
    try:
        read = runtime_git.run(tree, "diff", "HEAD", "--binary", env=runtime_git.environment(account=True), timeout=20, decode=None)
        if read.returncode:
            raise RuntimeError(f"git diff failed (exit {read.returncode}): {read.stderr.decode(errors='replace').strip()[-500:]}")
        if read.stdout:
            written.append(stem.with_suffix(".dirty.diff"))
            written[-1].write_bytes(read.stdout)
        present = [name for name in names if (tree / name).is_symlink() or (tree / name).exists()]
        if present:
            written.append(stem.with_suffix(".dirty.tar"))
            with tarfile.open(written[-1], "w") as archive:
                for name in present:
                    archive.add(tree / name, arcname=name)
    except (OSError, tarfile.TarError, RuntimeError) as error:
        raise Refused(f"{tree} has files that could not be saved before removal: {error}") from error
    return written


def _allowed(row: dict, mode: str, reason: str) -> None:
    """Raise Refused unless ``mode`` may be applied to this tree."""
    if mode == "abandon" and not reason.strip():
        raise Refused("--abandon needs a reason")
    if mode == "abandon" and row["branch"] == "(detached)" and row["unlanded"]:
        raise Refused(f"{row['path']} has unlanded commits on no branch; use --bundle")
    if mode == "landed" and not row["landed"] and not row["new"]:
        raise Refused(f"{row['path']} is not landed: {row['unlanded']} unlanded commits, {row['dirty']} dirty files; "
                      "land it, or --bundle / --abandon 'reason'")
    if mode == "bundle" and row["dirty"]:
        raise Refused(f"{row['path']} has {row['dirty']} dirty files a bundle cannot hold; preserve them before cleanup")
    if mode == "bundle" and not row["unlanded"]:
        raise Refused(f"{row['path']} has no unlanded commits to bundle; use --landed")


def _drop_branch(primary: Tree, tip: str, branch: str) -> dict:
    """Delete the branch of a removed landed tree when development holds all of it; what became of it."""
    try:
        sha = git(primary.path, "rev-parse", "--verify", f"refs/heads/{branch}")
        why = branches.protected(branch, primary.branch) or branches.development_holds(primary.path, tip, sha)
        if why:
            return {"branch_kept": why}
        branches.delete_local(primary.path, branch, sha)
    except RuntimeError as error:
        return {"branch_kept": str(error)}
    return {"branch_deleted": sha}


def close(root: Path | str, path: Path | str, decision: tuple[str, str]) -> dict:
    """Remove one tree on a decision, (mode, reason): ``landed``, ``bundle`` or ``abandon``.

    ``landed`` also deletes the branch when development holds all of it. ``bundle`` removes
    the tree after a verified bundle holds its commits. ``abandon`` removes the tree after its uncommitted
    changes are written next to the bundles. Both keep the branch and set its description to
    ``bundled: PATH`` or ``abandoned: REASON``. A lock of a process that has exited, and the harness's own lock on a tree
    its agent finished, are lifted; any other lock keeps the tree.
    """
    mode, reason = decision
    target, here = Path(path).resolve(), Path.cwd().resolve()
    found = listing(root)
    primary = found[0]
    if target == primary.path or target == here or target in here.parents:
        raise Refused("close runs from outside the tree and never on the primary checkout")
    tree = next((t for t in found[1:] if t.path == target), None)
    if tree is None:
        raise Refused(f"{target} is not a worktree of this repository")
    tip = branches.landed_tip(primary.path, primary.head)[1]
    row = standing(tree, tip, 0.0)
    _allowed(row, mode, reason)
    saved = bundle(primary.path, row, tip) if mode == "bundle" else ""
    kept = salvage(primary.path, target, row) if mode == "abandon" and row["dirty"] else []
    head = git(target, "rev-parse", "HEAD") if mode == "abandon" else removal_content(target)
    if head != row["head"]:
        raise Refused(f"{target} changed HEAD before cleanup")
    if tree.stale_lock or (tree.harness and str(target) in finished(primary.path)):
        git(primary.path, "worktree", "unlock", str(target))
    git(primary.path, "worktree", "remove", *(["--force"] if kept else []), str(target))
    if target.exists() or any(t.path == target for t in listing(primary.path)):
        raise Refused(f"{target} remains after cleanup")
    resume(primary.path, target)
    done = {"path": str(target), "branch": row["branch"], "head": row["head"], "mode": mode,
            "reason": reason, "bundle": str(saved), "salvage": [str(p) for p in kept]}
    if mode != "landed" and tree.branch:
        git(primary.path, "config", f"branch.{tree.branch}.description", f"{CLOSED[mode]}: {saved or reason.strip()}")
    elif tree.branch:
        done.update(_drop_branch(primary, tip, tree.branch))
    return done


def occupied(path: Path, directories: list[str | None]) -> bool:
    """Whether any of the working ``directories`` is the tree or inside it; an unreadable one (``None``) may be."""
    return any(d is None or procscan.under(d, str(path)) for d in directories)


def in_use(path: Path, directories: list[str | None]) -> bool:
    """Whether anything but the tree's leftovers works in it (``directories``, the working directory of every process) or runs from it."""
    left, rest = leftovers.found(path), list(directories)
    for process in left:
        with contextlib.suppress(*procscan.UNREADABLE, ValueError):
            rest.remove(process.cwd())
    return occupied(path, rest) or bool(procscan.inside(path, ("exe", "program"), apart=leftovers.own() | {process.pid for process in left}))


def _rested(row: dict, now: float, minimum: float, held: bool, marked: float | None) -> bool:
    """Whether a landed or new tree has waited long enough: an owned one a day untouched; a finished landed one not at
    all, a finished new one ``minimum`` since it was finished; any other ``minimum`` untouched, a day when it is new."""
    if marked is not None and not held:
        return not row["new"] or now - marked >= minimum
    return now - touched(Path(row["path"])) >= (max(minimum, NEW_MIN_AGE_S) if held or row["new"] else minimum)


def sweep(root: Path | str, now: float, working: Callable[[], list[str | None]], minimum: float = MIN_AGE_S,
          owned: Callable[[], set[str]] = set) -> tuple[list[dict], list[tuple[str, str]]]:
    """Close every landed or new tree that has waited long enough (``_rested``); the closed trees and (path, why) for those
    that could not be closed, or are finished and stayed.

    ``working`` lists the working directory of every running process; ``owned`` names the paths, directory names and
    branches a live agent or claim holds (the directory name of a finished tree does not count). A tree that holds work, a
    locked tree (but for a finished tree's harness lock) and a tree anything but its tests' leftovers works in or runs from
    are left alone, and no process of theirs is signalled.
    """
    closed, stayed = [], []
    done = finished(root)
    for row in rows(root, now):
        path, marked = Path(row["path"]), done.get(row["path"])
        if not (row["landed"] or row["new"]) or (row["locked"] and not (marked is not None and row["harness"])):
            continue
        try:
            names = {row["path"], row["branch"]} | (set() if marked is not None else {path.name})
            if not _rested(row, now, minimum, bool(names & owned()), None if marked is None else marked[0]):
                continue
            busy = in_use(path, working())
            if not busy:
                leftovers.stop(path)
                busy = occupied(path, working())
            if busy:
                if marked is not None:
                    stayed.append((row["path"], "a process is still working in it"))
                continue
            closed.append(close(root, path, ("landed", "")))
        except (Refused, RuntimeError, OSError) as error:
            stayed.append((row["path"], str(error)))
    return closed, stayed
