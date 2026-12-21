"""One meaning of "runs older code": the process began before the selected runtime was verified AND it runs from the tree of another runtime.

The broker (`runtime_age.is_older`), the node's supervisor (`node_launch`) and the stray scan (`strays`) all ask `runtime_age.older`. A process
that runs from no runtime's tree, the source checkout above all, is never older.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from poolhouse import runtime_age

VERIFIED = 10_000.0
BEFORE = VERIFIED - 3600
AFTER = VERIFIED + 3600


@pytest.fixture
def runtimes(tmp_path: Path) -> tuple[Path, Path]:
    """The selected runtime's prefix (verified at `VERIFIED`) and another runtime's, in one runtimes directory."""
    selected, other = (tmp_path / (commit * 40) / "tree" for commit in ("b", "a"))
    for prefix in (selected, other):
        (prefix / "bin").mkdir(parents=True)
    (selected / runtime_age.MARK).write_text(json.dumps({"verified_at": VERIFIED}), encoding="utf-8")
    return selected, other


def python_of(prefix: Path) -> tuple[str, ...]:
    return (str(prefix / "bin" / "python"), "-m", "poolhouse.serve.cli", "broker")


def test_a_process_that_began_before_the_verification_and_runs_from_another_runtime_is_older(runtimes):
    selected, other = runtimes
    assert runtime_age.older(python_of(other), BEFORE, selected)


def test_a_process_that_runs_from_the_selected_runtime_is_not_older_however_long_ago_it_began(runtimes):
    selected, _other = runtimes
    assert not runtime_age.older(python_of(selected), BEFORE, selected), "a host that replaced itself with exec keeps its start time"


def test_a_process_that_began_after_the_verification_is_not_older_whichever_runtime_it_runs_from(runtimes):
    selected, other = runtimes
    assert not runtime_age.older(python_of(other), AFTER, selected)
    assert not runtime_age.older(python_of(other), VERIFIED + runtime_age.SLACK_S - 1, selected), "within the slack of the verification"
    assert runtime_age.older(python_of(other), VERIFIED - runtime_age.SLACK_S - 1, selected)


@pytest.mark.parametrize("argv", [
    ("/repo/.venv/bin/python", "-m", "poolhouse.serve.cli", "broker"),   # the source checkout
    ("/usr/bin/python3", "-c", "pass"),
    ("poolhouse-node", "run"),
    (),
])
def test_a_process_that_runs_from_no_runtime_is_never_older(runtimes, argv):
    selected, _other = runtimes
    assert not runtime_age.older(argv, BEFORE, selected)


def test_only_a_commit_folder_beside_the_selected_runtime_is_a_runtime_tree(runtimes):
    selected, other = runtimes
    root = selected.parent.parent
    assert runtime_age.tree_of(python_of(other), selected) == other
    assert runtime_age.tree_of((str(root / "selected.json"),), selected) is None
    assert runtime_age.tree_of((str(root / "not-a-commit" / "tree" / "bin" / "python"),), selected) is None
    assert runtime_age.tree_of((str(other),), selected) is None, "the tree itself is not a program in it"
    assert runtime_age.tree_of(("/elsewhere/" + "a" * 40 + "/tree/bin/python",), selected) is None


def test_a_runtime_that_was_never_verified_makes_nothing_older(runtimes):
    selected, other = runtimes
    (selected / runtime_age.MARK).unlink()
    assert not runtime_age.older(python_of(other), BEFORE, selected)
    assert runtime_age.older(python_of(other), BEFORE, selected, VERIFIED), "a caller that already read the mark says so"
    assert not runtime_age.older(python_of(other), BEFORE, selected, 0.0)
