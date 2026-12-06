"""job-types counts classes named Job under src/poolhouse: one job type is the target, so the count may only fall to it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
from gates import job_types  # noqa: E402


def _found(tmp_path: Path, **files: str) -> list[str]:
    for name, source in files.items():
        where = tmp_path / "src" / "poolhouse" / f"{name}.py"
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text(source, encoding="utf-8")
    return [f"{f.path}:{f.line}" for f in job_types.find(tmp_path)]


def test_a_planted_class_named_job_is_found(tmp_path: Path) -> None:
    assert _found(tmp_path, one="class Job:\n    pass\n") == ["src/poolhouse/one.py:1"]


def test_every_class_named_job_counts_nested_and_dataclass_ones_too(tmp_path: Path) -> None:
    found = _found(tmp_path, one="from dataclasses import dataclass\n@dataclass(frozen=True)\nclass Job:\n    pass\n",
                   two="class Outer:\n    class Job:\n        pass\n", three="class Job(Base):\n    pass\n")
    assert len(found) == 3


@pytest.mark.parametrize("source", [
    "class JobRecord:\n    pass\n", "class SetupJob:\n    pass\n", "class JobRunner:\n    pass\n",
    "def Job():\n    pass\n", "Job = 1\n", "x = 'class Job:'\n",
])
def test_a_name_that_only_contains_job_is_not_a_job_type(tmp_path: Path, source: str) -> None:
    assert _found(tmp_path, one=source) == []


def test_examples_are_outside_the_count(tmp_path: Path) -> None:
    where = tmp_path / "examples" / "rbmk" / "web" / "jobs.py"
    where.parent.mkdir(parents=True)
    where.write_text("class Job:\n    pass\n", encoding="utf-8")
    assert job_types.find(tmp_path) == []


def test_the_budget_is_at_least_the_one_job_type_left_at_the_end() -> None:
    held = json.loads((REPO / "budgets.json").read_text(encoding="utf-8"))["job-types"]
    assert held >= job_types.TARGET
