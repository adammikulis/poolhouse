"""The check that tests run as an agent's launcher runs them (`scripts/agent_task_suite.py`), over PLUMBING stages whose `scripts/test` is a
shell script."""

from __future__ import annotations

import agent_task_suite
import pytest
import yaml
from conftest import REPO

from poolhouse.isolation import test_run
from tests.sandbox_kit import seatbelt  # noqa: F401  (a fixture)
from tests.test_isolation_test_run import project


@pytest.mark.usefixtures("seatbelt")
def test_it_runs_the_stages_tests_through_the_launcher_follows_a_long_run_and_exits_as_it_did(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_run, "FOLLOW", 1.0)
    stage = project(tmp_path, 'echo "asked $*"\n/bin/sleep 3\necho "fenced ${POOLHOUSE_TEST_RUN:+yes}"\nexit 3\n')
    assert agent_task_suite.check(stage, ["-n", "2", "tests/test_a.py"]) == 3
    said = capsys.readouterr().out
    assert "asked all -n 2 tests/test_a.py" in said and "fenced yes" in said and "still running" in said


def test_an_agent_names_its_files_and_the_whole_run_is_the_nightly_jobs(monkeypatch, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    assert agent_task_suite.main([]) == 4
    assert "name the test files" in capsys.readouterr().err
    steps = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["agent-task-suite"]
    assert steps["runs-on"].startswith("macos") and "schedule" in steps["if"]
    assert any(step.get("run", "").strip().endswith("python scripts/agent_task_suite.py -n 3") for step in steps["steps"])
