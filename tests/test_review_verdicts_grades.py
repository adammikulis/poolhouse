"""The review-verdict hook recognises the command that records a grade: `poolhouse job grade`, the agent module's own command line, and
the names it was reached by before them."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "hooks"))
import review_verdicts


@pytest.mark.parametrize("words", [
    ["poolhouse", "job", "grade", "quick-fix", "accept", "--critique", "right"],
    ["python3", "-m", "poolhouse.agent_jobs", "grade", "quick-fix", "accept", "--critique", "right"],
    ["python3", "-m", "poolhouse.agent_tasks", "grade", "quick-fix", "accept", "--critique", "right"],
])
def test_a_grade_of_the_job_command_is_a_verdict(words: list[str]) -> None:
    assert review_verdicts.grades(words)


@pytest.mark.parametrize("words", [
    ["poolhouse", "job", "record", "quick-fix"],
    ["poolhouse", "job", "status"],
    ["poolhouse", "grade", "quick-fix"],
])
def test_another_verb_or_another_command_is_not(words: list[str]) -> None:
    assert not review_verdicts.grades(words)
