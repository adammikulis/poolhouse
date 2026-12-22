"""An ordinary change never picks a near-full run, and what it picks covers it."""

from pathlib import Path

import affected
import pytest

ROOT = Path(__file__).resolve().parents[1]


def many(count: int) -> set[str]:
    return {f"tests/test_{number}.py" for number in range(count)}


def test_a_small_selection_is_run_whole():
    files = many(affected.LIMIT)
    assert affected.bounded(ROOT, affected.Selection(), files) == (sorted(files), "")


@pytest.mark.slow
@pytest.mark.timeout(900)   # a selection reads the whole tree
@pytest.mark.parametrize("changed", ["scripts/hooks/workspace_hook.py", "scripts/hooks/find_python.py", "scripts/sealed_git.py"])
def test_a_change_the_hooks_reach_keeps_their_tests_within_the_limit(changed):
    picked = affected.select(ROOT, [changed])
    kept = affected.runnable(ROOT, picked)
    assert len(kept) <= affected.LIMIT
    assert set(affected.HOOK_TESTS) <= set(kept)


def test_no_selection_outside_ci_runs_a_test_that_changes_the_device(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    files = many(3) | affected.REAL_DEVICE
    kept, note = affected.bounded(ROOT, affected.Selection(), files)
    assert kept == sorted(many(3)) and all(name in note for name in affected.REAL_DEVICE)
    monkeypatch.setenv("CI", "true")
    assert set(affected.bounded(ROOT, affected.Selection(), files)[0]) >= affected.REAL_DEVICE


def test_a_bounded_selection_names_what_it_leaves_out():
    files = many(affected.LIMIT + 1)
    kept, note = affected.bounded(ROOT, affected.Selection(), files)
    assert kept == [] and all(name in note for name in files)
