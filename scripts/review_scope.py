"""When a pull request that is behind the development branch may be accepted, in code (docs/landing.md, "Review of a pull request").
Standard library only; `scripts/lead-review` reads it.

The branch's checks ran on GitHub's merge of its head with the development branch as of its last push, so a branch that is behind is accepted
only where that merge cannot matter: no path changed on both sides, and everything the branch changes is a plain test or a plain document that
nothing else reads. Everything not named here is refused (a default deny), so a path nobody listed needs development merged in first.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable
from pathlib import Path

__all__ = ["pinned_tests", "stale_refusal"]

DENIED = (
    # what agents read as their rules, what hooks and tests read as data, and what decides what a gate accepts (matched on the lower-cased path)
    "docs/agent-policy.md", "docs/github-protection.md", "docs/landing.md", "docs/gates.md", "docs/glossary.md", "docs/commands.md",
    "docs/*agents.md", "docs/*claude*.md", "docs/agent-rules.md", "docs/person-delegation.md", "docs/*security*", "docs/*keystore*",
    "docs/*redteam*",
    # tests that guard something, the gate tests, shared kits and support files, and the tests that pin workflows and checks
    "tests/*conftest.py", "tests/*__init__.py", "tests/test_budgets.py", "tests/test_wiring.py", "tests/test_layers.py",
    "tests/*kit*", "tests/*kernel*", "tests/*support*", "tests/*world*",
    "tests/*redteam*", "tests/*guard*", "tests/*auth*", "tests/*sentinel*", "tests/*isolation*", "tests/*keystore*", "tests/*keychain*",
    "tests/*sandbox*", "tests/*secret*", "tests/*credential*", "tests/*weakened*", "tests/*lead_review*", "tests/*review_scope*",
    "tests/*github_protection*", "tests/*dev_branch_rule*", "tests/*hooks_*", "tests/*hook_*", "tests/*gate*",
    "tests/*workflow*", "tests/*release*", "tests/*budget*", "tests/*glossary*", "tests/*vocabulary*",
    "tests/*untrusted*", "tests/*taint*", "tests/*security*", "tests/*attack*", "tests/*transport*", "tests/*supply_chain*",
    "tests/*leak*", "tests/*real_state*", "tests/*no_bypass*", "tests/*http_trust*", "tests/*protected*", "tests/*denied*",
    "tests/*privacy*", "tests/*redact*", "tests/*trust*", "tests/*signing*", "tests/*person*",
)
"""Documents and tests that need development merged in even when nothing else is shared."""

TOO_MANY = 300
"""GitHub lists at most this many files of a comparison; a comparison that fills it is not known whole."""

TOKEN = re.compile(r"test_[A-Za-z0-9_]+")


def pinned_tests(root: Path) -> frozenset[str]:
    """Every name beginning ``test_`` the workflows, the scripts (the gates and `poolhouse test` among them) and `tests/conftest.py` of the tree at ``root``
    mention. A mention that ends in an underscore is a prefix. A test file whose stem is one of these (or starts with a prefix) is one something
    relies on, so a change to it needs a full review."""
    found: set[str] = set()
    files = [*root.glob(".github/workflows/*.yml"), *(p for p in (root / "scripts").rglob("*") if p.is_file()), root / "tests" / "conftest.py"]
    for path in files:
        try:
            found |= set(TOKEN.findall(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return frozenset(found)


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _denied(path: str) -> bool:
    return _matches(path.lower(), DENIED)


def _plain_test(path: str) -> bool:
    """A `test_*.py` file directly in `tests/` (case-sensitive, as git is): every other file there is read by `conftest.py` or by other tests."""
    return path.startswith("tests/test_") and path.endswith(".py") and "/" not in path[len("tests/"):]


def _plain_document(path: str) -> bool:
    """A `docs/NAME.md` file with no folder in its path."""
    return path.startswith("docs/") and path.endswith(".md") and "/" not in path[len("docs/"):]


def _pinned(path: str, pinned: frozenset[str]) -> bool:
    stem = path[len("tests/"):-len(".py")]
    return stem in pinned or any(stem.startswith(p) for p in pinned if p.endswith("_"))


def stale_refusal(behind_by: int, pull_files: Iterable[str], base_files: Iterable[str], listed: int | None = None,
                  pinned: frozenset[str] = frozenset()) -> str:
    """Why a pull request that is ``behind_by`` commits behind development is not accepted yet, or an empty string.

    ``pull_files`` are the paths the pull request changes, ``base_files`` those development changed since the branch left it (renamed
    files under both names), ``listed`` the most files either comparison listed, ``pinned`` the names ``pinned_tests`` found. Accepted only when
    no path is in both and every path the pull request changes is a plain test (``_plain_test``) that nothing pins or a plain document
    (``_plain_document``), none of ``DENIED``. Anything else (source, scripts, contracts, rule files, workflows) needs development merged in and
    the result reviewed."""
    if behind_by <= 0:
        return ""
    if listed is not None and listed >= TOO_MANY:
        return f"a comparison lists {listed} files, which is the most GitHub shows, so what the branch changes is not known whole: merge development into it"
    mine = set(pull_files)
    shared = sorted(mine & set(base_files))
    if shared:
        shown = ", ".join(shared[:5]) + (f" and {len(shared) - 5} more" if len(shared) > 5 else "")
        return f"the branch is {behind_by} commits behind development, which changed {shown} too: merge development into it, push, and review the result"
    other = sorted(n for n in mine if ".." in n.split("/") or _denied(n)
                   or not ((_plain_test(n) and not _pinned(n, pinned)) or _plain_document(n)))
    if other:
        shown = ", ".join(other[:5]) + (f" and {len(other) - 5} more" if len(other) > 5 else "")
        return (f"the branch is {behind_by} commits behind development and changes {shown}, which is more than plain tests and documents nothing "
                "relies on, so the merge result must be checked: merge development into it, push, and review the result")
    return ""
