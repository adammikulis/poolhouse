"""A branch whose every change development holds, and its removal: locally, and the one its merge left on the remote.

`development_holds` is the one proof: development has every commit of the branch (as itself or as the same patch) and merging
it into development would change nothing. A protected name is never deleted, and a remote branch with an open pull request stays. `delete_remote`
pushes the deletion with ``DELETE_ENV`` set, and ``scripts/hooks/pre-push`` asks `push_refusal` for the same proof before it lets
that one deletion through.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from poolhouse import devbranch
from poolhouse.gitstate import git

__all__ = ["DELETE_ENV", "delete_local", "delete_remote", "development_holds", "landed_tip", "open_pull_requests", "protected",
           "push_refusal", "remote_refusal", "unlanded"]

DELETE_ENV = "POOLHOUSE_DELETE_BRANCH"
"""The ref a deletion push names, set by `delete_remote` alone; the push hook refuses a deletion without it."""
REMOTE = "origin"
NETWORK_S = 60.0
KEPT_PREFIXES = ("backup/", "promote/", "release/", "release-")
VERSION = re.compile(r"v?\d+(\.\d+)+(-?dev)?")


def landed_tip(root: Path | str, primary_head: str) -> tuple[str, str]:
    """(name, commit) landed work must be in: origin's development branch, else the local one, else the primary checkout's HEAD."""
    name = devbranch.development_branch(root)
    for label, ref in ((f"{REMOTE}/{name}", f"refs/remotes/{REMOTE}/{name}"), (name, f"refs/heads/{name}")):
        try:
            return label, git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        except RuntimeError:
            continue
    return "the development branch", primary_head


def unlanded(root: Path | str, tip: str, ref: str) -> int:
    """Commits of ``ref`` that development lacks: patches it does not hold, and merges it does not contain."""
    plus = sum(1 for line in git(root, "cherry", tip, ref).splitlines() if line.startswith("+"))
    return plus + int(git(root, "rev-list", "--merges", "--count", f"{tip}..{ref}"))


def development_holds(root: Path | str, tip: str, ref: str) -> str:
    """Why development (``tip``) does not hold all of ``ref``; empty when it has every commit of it and merging it changes nothing."""
    try:
        if not int(git(root, "rev-list", "--count", f"{tip}..{ref}")):
            return ""
        count = unlanded(root, tip, ref)
        if count:
            return f"it has {count} {'commit' if count == 1 else 'commits'} development lacks"
        merged = git(root, "merge-tree", "--write-tree", "--no-messages", tip, ref).split()[0]
        if merged != git(root, "rev-parse", f"{tip}^{{tree}}"):
            return "merging it into development would change development"
    except (RuntimeError, IndexError) as error:
        return f"it could not be proved to be in development ({error})"
    return ""


def protected(name: str, dev: str) -> str:
    """Why the branch ``name`` is never deleted; empty when it may be."""
    if name in (*devbranch.PROTECTED, dev, "HEAD") or name.startswith(KEPT_PREFIXES) or VERSION.fullmatch(name):
        return f"{name} is a protected branch"
    return ""


def open_pull_requests(root: Path | str) -> set[str]:
    """The head branches of the open pull requests, as ``gh`` lists them; RuntimeError when it cannot."""
    try:
        done = subprocess.run(["gh", "pr", "list", "--state", "open", "--limit", "1000", "--json", "headRefName"], cwd=root,
                              capture_output=True, text=True, check=False, timeout=NETWORK_S, stdin=subprocess.DEVNULL)
        if done.returncode:
            raise RuntimeError(f"gh could not list the open pull requests: {done.stderr.strip()[:200]}")
        return {row["headRefName"] for row in json.loads(done.stdout)}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
        raise RuntimeError(f"gh could not list the open pull requests: {error}") from error


def remote_refusal(root: Path | str, name: str, sha: str, open_prs: Callable[[Path | str], set[str]] = open_pull_requests) -> str:
    """Why the remote branch ``name`` at commit ``sha`` stays on the remote; empty when it may be deleted."""
    dev = devbranch.development_branch(root)
    if why := protected(name, dev):
        return why
    try:
        tip = git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/{REMOTE}/{dev}^{{commit}}")
        git(root, "cat-file", "-e", f"{sha}^{{commit}}")
    except RuntimeError:
        return f"fetch first: {REMOTE}/{dev} or the commit {sha[:12]} is not in this repository"
    if why := development_holds(root, tip, sha):
        return why
    try:
        return "it has an open pull request" if name in open_prs(root) else ""
    except RuntimeError as error:
        return str(error)


def push_refusal(root: str, remote: str, ref: str, sha: str) -> str:
    """The push hook's question about a deletion of ``ref``, whose remote tip is ``sha``: why it is refused, or empty."""
    if remote != REMOTE or not ref.startswith("refs/heads/"):
        return f"only a branch of {REMOTE} is deleted"
    return remote_refusal(root, ref.removeprefix("refs/heads/"), sha)


def delete_local(root: Path | str, name: str, sha: str) -> None:
    """Delete the local branch ``name`` if it is still at ``sha``, with its settings; RuntimeError when it has moved."""
    git(root, "update-ref", "-d", f"refs/heads/{name}", sha)
    try:
        git(root, "config", "--local", "--remove-section", f"branch.{name}")
    except RuntimeError:
        return    # a branch with no settings of its own


def delete_remote(root: Path | str, remote: str, name: str, sha: str) -> str:
    """Delete the branch ``name`` of ``remote`` if it is still at ``sha``; empty, or why it stays (the push hook's reason too)."""
    ref = f"refs/heads/{name}"
    env = {**os.environ, DELETE_ENV: ref, "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(["git", "-C", str(root), "push", f"--force-with-lease={ref}:{sha}", remote, f":{ref}"], env=env,
                              capture_output=True, text=True, check=False, timeout=NETWORK_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"the deletion did not finish ({error})"
    return "" if not done.returncode else " ".join(done.stderr.split())[:400]
