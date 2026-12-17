"""What a pull request's review may rest on, in code: the paths a delta re-review may cover, and when a branch that is behind the
development branch may be accepted (docs/landing.md, "Review of a pull request"). Standard library only; `scripts/lead-review` reads it.

A delta re-review stands on an earlier accept of the same pull request and covers only what changed since, so it is allowed only where
the change cannot alter what the product, a guard or a check does: tests (not those that guard anything), documentation (not the
documents that give agents their rules) and the main CI workflow. Everything not named here is refused, so a path nobody listed needs
a full review.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable

__all__ = ["delta_refusal", "stale_refusal"]

DELTA_ALLOWED = ("tests/*.py", "docs/*.md", ".github/workflows/ci.yml")
"""The only paths a delta may touch (`*` crosses a slash, so these reach every depth; a path with a `..` part is refused first)."""

DELTA_DENIED = (
    # what agents read as their rules, and what decides what a gate accepts
    "docs/agent-policy.md", "docs/github-protection.md", "docs/landing.md", "docs/gates.md",
    # tests that guard something, the gate tests, the test kernel and its fixtures
    "tests/*conftest.py", "tests/test_budgets.py", "tests/test_wiring.py", "tests/test_layers.py", "tests/known-fixtures.txt",
    "tests/*redteam*", "tests/*guard*", "tests/*auth*", "tests/*sentinel*", "tests/*isolation*", "tests/*keystore*",
    "tests/*sandbox*", "tests/*secret*", "tests/*credential*", "tests/*weakened*", "tests/*lead_review*",
)
"""Paths inside the allowed ones that still need a full review."""

SECURITY = (
    "src/poolhouse/isolation/*", "src/poolhouse/guard/*", "src/poolhouse/sandbox/*", "src/poolhouse/sentinel/*",
    "src/poolhouse/taint/*", "src/poolhouse/credentials/*", "src/poolhouse/redact/*",
    "src/poolhouse/authority.py", "src/poolhouse/keystore*.py", "src/poolhouse/caller.py", "src/poolhouse/worktreerules.py",
    "src/poolhouse/secretpaths.py", "src/poolhouse/protectedwrites.py", "src/poolhouse/httpguard.py", "src/poolhouse/board/person.py",
    "src/poolhouse/workspace/harness_ancestry.py", "src/poolhouse/fleet/signing.py", "src/poolhouse/fleet/updates.py",
    "app/poolhouse-authority/*", "app/poolhouse-node/*", "scripts/hooks/*", "scripts/gates/*", "scripts/lead-review",
    "scripts/review_scope.py", ".github/*",
)
"""Where a branch that is behind development is accepted only once development is merged into it: isolation, authority, the
keystore, the sentinel and what judges a change."""

TOO_MANY = 300
"""GitHub lists at most this many files of a comparison; a comparison that fills it is not known whole."""


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def delta_refusal(files: Iterable[str], listed: int | None = None) -> str:
    """Why a change of ``files`` (every path it touches, a renamed file under both names) is not a delta a re-review may cover, or an
    empty string when it is. ``listed`` is how many files the comparison listed, when that may be capped."""
    names = sorted(set(files))
    if listed is not None and listed >= TOO_MANY:
        return f"the comparison lists {listed} files, which is the most GitHub shows, so the delta is not known whole"
    if not names:
        return "the delta changes no file, so there is nothing to re-review; review the commit as it is"
    outside = [n for n in names if ".." in n.split("/") or n.startswith("/") or not _matches(n, DELTA_ALLOWED) or _matches(n, DELTA_DENIED)]
    if outside:
        shown = ", ".join(outside[:5]) + (f" and {len(outside) - 5} more" if len(outside) > 5 else "")
        return (f"a delta re-review covers only tests, documentation and ci.yml, and this one also touches {shown}: "
                "it needs a full review of the commit, not a delta")
    return ""


def stale_refusal(behind_by: int, pull_files: Iterable[str], base_files: Iterable[str]) -> str:
    """Why a pull request that is ``behind_by`` commits behind development is not accepted yet, or an empty string.

    ``pull_files`` are the paths the pull request changes, ``base_files`` those development changed since the branch left it (renamed
    files under both names). A branch that is behind is accepted when no path is in both and the pull request touches none of the
    ``SECURITY`` paths; the checks it already passed ran on the merge result of its last push, so only these two cases need the merge
    to be seen again."""
    if behind_by <= 0:
        return ""
    mine = set(pull_files)
    shared = sorted(mine & set(base_files))
    if shared:
        shown = ", ".join(shared[:5]) + (f" and {len(shared) - 5} more" if len(shared) > 5 else "")
        return f"the branch is {behind_by} commits behind development, which changed {shown} too: merge development into it, push, and review the result"
    sensitive = sorted(n for n in mine if _matches(n, SECURITY))
    if sensitive:
        shown = ", ".join(sensitive[:5]) + (f" and {len(sensitive) - 5} more" if len(sensitive) > 5 else "")
        return (f"the branch is {behind_by} commits behind development and changes {shown}, where the merge result must be checked: "
                "merge development into it, push, and review the result")
    return ""
