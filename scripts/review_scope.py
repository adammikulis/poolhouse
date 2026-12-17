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

DELTA_ALLOWED = ("tests/test_*.py", "docs/*.md", ".github/workflows/ci.yml")
"""The only paths a delta may touch. In `tests/` that is a test file directly in the folder (`_plain_test`): every other file there (helper
modules, plugins, fixtures, `pool_check/`) is read by `conftest.py` or by other tests and changes how every test runs, so it is never a delta."""

DELTA_DENIED = (
    # what agents read as their rules, what hooks and tests read as data, and what decides what a gate accepts (lower case: see ``_denied``)
    "docs/agent-policy.md", "docs/github-protection.md", "docs/landing.md", "docs/gates.md", "docs/glossary.md", "docs/commands.md",
    "docs/*agents.md", "docs/*claude*.md", "docs/agent-rules.md", "docs/person-delegation.md", "docs/redteam/*",
    # tests that guard something, the gate tests, the test kernel, shared kits and support files, and the tests that pin workflows and checks
    "tests/*conftest.py", "tests/*__init__.py", "tests/test_budgets.py", "tests/test_wiring.py", "tests/test_layers.py",
    "tests/test_no_data_files.py", "tests/test_affected_scripts.py", "tests/test_onboard_human.py", "tests/test_cli_reference.py",
    "tests/test_documented_env_vars.py", "tests/test_net_no_bypass.py",
    "tests/known-fixtures.txt", "tests/*kit*", "tests/*kernel*", "tests/*support*", "tests/*world*",
    "tests/*redteam*", "tests/*guard*", "tests/*auth*", "tests/*sentinel*", "tests/*isolation*", "tests/*keystore*",
    "tests/*sandbox*", "tests/*secret*", "tests/*credential*", "tests/*weakened*", "tests/*lead_review*", "tests/*review_scope*",
    "tests/*github_protection*", "tests/*dev_branch_rule*", "tests/*hooks_*", "tests/*hook_*", "tests/*_gate*", "tests/*gates*",
    "tests/*workflow*", "tests/*release*", "tests/*budget*", "tests/*glossary*", "tests/*vocabulary*",
)
"""Paths inside the allowed ones that still need a full review. Matched against the lower-cased path, so a file system that ignores case
cannot slip `Conftest.py` past them."""

PINNING = ("tests/*ci_*", "tests/*workflow*", "tests/*release*", "tests/*github_protection*", "tests/*dev_branch_rule*", "tests/*_gate*")
"""Tests that pin what a workflow does: `ci.yml` changed together with one of them is not a delta, since the job and its pin move at once."""

TOO_MANY = 300
"""GitHub lists at most this many files of a comparison; a comparison that fills it is not known whole."""


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _plain_test(path: str) -> bool:
    """Whether ``path`` is a `test_*.py` file directly in `tests/` (case-sensitive, as git is)."""
    return path.startswith("tests/test_") and path.endswith(".py") and "/" not in path[len("tests/"):]


def _allowed(path: str) -> bool:
    return _plain_test(path) or _matches(path, ("docs/*.md", ".github/workflows/ci.yml"))


def _denied(path: str) -> bool:
    return _matches(path.lower(), DELTA_DENIED)


def delta_refusal(files: Iterable[str], listed: int | None = None) -> str:
    """Why a change of ``files`` (every path it touches, a renamed file under both names) is not a delta a re-review may cover, or an
    empty string when it is. ``listed`` is how many files the comparison listed, when that may be capped."""
    names = sorted(set(files))
    if listed is not None and listed >= TOO_MANY:
        return f"the comparison lists {listed} files, which is the most GitHub shows, so the delta is not known whole"
    if not names:
        return "the delta changes no file, so there is nothing to re-review; review the commit as it is"
    outside = [n for n in names if ".." in n.split("/") or n.startswith("/") or not _allowed(n) or _denied(n)]
    if outside:
        shown = ", ".join(outside[:5]) + (f" and {len(outside) - 5} more" if len(outside) > 5 else "")
        return (f"a delta re-review covers only tests, documentation and ci.yml, and this one also touches {shown}: "
                "it needs a full review of the commit, not a delta")
    if ".github/workflows/ci.yml" in names and any(_matches(n.lower(), PINNING) for n in names):
        return "ci.yml changes together with a test that pins a workflow, so the job and its pin move at once: it needs a full review, not a delta"
    return ""


def stale_refusal(behind_by: int, pull_files: Iterable[str], base_files: Iterable[str], listed: int | None = None) -> str:
    """Why a pull request that is ``behind_by`` commits behind development is not accepted yet, or an empty string.

    ``pull_files`` are the paths the pull request changes, ``base_files`` those development changed since the branch left it (renamed
    files under both names), ``listed`` the most files either comparison listed. A branch that is behind is accepted only when no path is in
    both and every path the pull request changes is a plain test or plain documentation (`tests/test_*.py` directly in `tests/` and `docs/*.md`, none of
    ``DELTA_DENIED``): anything else (source, scripts, contracts, rule files, workflows) needs development merged in and the result
    reviewed, because the checks ran on the merge as of the last push. A default deny: a path nobody listed is never accepted behind."""
    if behind_by <= 0:
        return ""
    if listed is not None and listed >= TOO_MANY:
        return f"a comparison lists {listed} files, which is the most GitHub shows, so what the branch changes is not known whole: merge development into it"
    mine = set(pull_files)
    shared = sorted(mine & set(base_files))
    if shared:
        shown = ", ".join(shared[:5]) + (f" and {len(shared) - 5} more" if len(shared) > 5 else "")
        return f"the branch is {behind_by} commits behind development, which changed {shown} too: merge development into it, push, and review the result"
    other = sorted(n for n in mine if ".." in n.split("/") or not ((_plain_test(n) or _matches(n, ("docs/*.md",))) and not _denied(n)))
    if other:
        shown = ", ".join(other[:5]) + (f" and {len(other) - 5} more" if len(other) > 5 else "")
        return (f"the branch is {behind_by} commits behind development and changes {shown}, which is more than plain tests and documentation, so the "
                "merge result must be checked: merge development into it, push, and review the result")
    return ""
