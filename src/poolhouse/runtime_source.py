"""Runtime source publication and epoch admission."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Protocol, runtime_checkable

from poolhouse import person, runtime_git
from poolhouse.runtime_git import COMMIT as COMMIT, DeployError as DeployError, git as git

FLOOR = "packaging/runtime-floor"


@runtime_checkable
class Reviewed(Protocol):
    """An independent approval of one exact unmerged commit, built by the caller that holds the review."""

    commit: str

    def check(self, primary: Path, commit: str) -> None:
        """Raise `DeployError` unless the approval still covers `commit` of `primary`."""


class Unpublished(DeployError):
    """The commit is on the local development branch and the remote's copy does not hold it yet."""

    def __init__(self, message: str, checkout: Path, commit: str) -> None:
        super().__init__(message)
        self.checkout, self.commit = checkout, commit


def resolve_commit(checkout: Path, ref: str = "HEAD") -> str:
    """The full commit a ref names in a checkout."""
    if ref.startswith("-"):
        raise DeployError(f"{ref!r} is not a ref")
    commit = git(checkout, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if not COMMIT.fullmatch(commit):
        raise DeployError(f"{ref} does not name a commit")
    return commit


def admit(checkout: Path, commit: str, *, allow_unmerged: bool | Reviewed = False) -> None:
    """Require published source or exact reviewed deployment authority."""
    runtime_git.primary(checkout)
    branch = git(checkout, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
    expected = os.environ.get("POOLHOUSE_DEV_BRANCH", "").strip()
    if (not branch or branch in {"main", "master"} or branch.startswith("promote/")
            or (expected and branch != expected)):
        raise DeployError("the primary checkout must be on its development branch")
    if allow_unmerged:
        if person.marked():
            if not isinstance(allow_unmerged, Reviewed):
                raise DeployError("an agent needs an exact reviewed runtime approval; a person at a terminal may confirm directly")
            allow_unmerged.check(checkout, commit)
        elif not person.is_terminal(sys.stdin) or not person.is_terminal(sys.stdout):
            raise DeployError("only a person at a terminal may deploy an unmerged commit")
        return
    for ref in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"):
        published = resolve_commit(checkout, ref)
        if git(checkout, "merge-base", commit, published, check=False) != commit:
            message = f"{commit[:7]} is not on the development branch published at origin/{branch}"
            raise Unpublished(message, checkout, commit) if ref.startswith("refs/remotes/") else DeployError(message)


def parse_epoch(text: str) -> int:
    """The integer in a runtime-floor file; 0 for an empty file, DeployError for anything else."""
    text = text.strip()
    if text and not text.isdigit():
        raise DeployError(f"{FLOOR} must hold one integer, not {text[:40]!r}")
    return int(text or 0)


def floor_of(checkout: Path, commit: str) -> int:
    """The lowest runtime epoch the source at `commit` accepts."""
    return parse_epoch(git(checkout, "show", f"{commit}:{FLOOR}", check=False))
