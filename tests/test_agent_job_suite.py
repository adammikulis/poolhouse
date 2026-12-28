"""The check that tests run as an agent's launcher runs them (`scripts/agent_job_suite.py`), over PLUMBING stages whose `poolhouse test` is a
shell script."""

from __future__ import annotations

import time

import psutil
import pytest
import yaml
from agent_job_suite import TIMED_OUT, check, main
from conftest import REPO

from poolhouse.isolation import test_run
from tests.sandbox_kit import seatbelt  # noqa: F401  (a fixture)
from tests.test_isolation_test_run import project

RUNNER = 'import subprocess\n\n\ndef main(argv):\n    return subprocess.call(["/bin/sh", "scripts/test", *argv])\n'
"""PLUMBING: the stage's runner, which hands ``poolhouse test`` to its shell script."""


def stage_running(tmp_path, script: str):
    stage = project(tmp_path, script)
    (stage / "scripts" / "testrun.py").write_text(RUNNER)
    return stage


@pytest.mark.usefixtures("seatbelt")
def test_it_runs_the_stages_tests_through_the_launcher_follows_a_long_run_and_exits_as_it_did(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_run, "FOLLOW", 1.0)
    stage = stage_running(tmp_path, 'echo "asked $*"\n/bin/sleep 3\necho "fenced ${POOLHOUSE_TEST_RUN:+yes}"\nexit 3\n')
    assert check(stage, ["-n", "2", "tests/test_a.py"]) == 3
    said = capsys.readouterr().out
    assert "asked all -n 2 tests/test_a.py" in said and "fenced yes" in said and "still running" in said


def nothing_runs(argument: str, within: float = 15.0) -> bool:
    """Whether no process of this computer has ``argument`` among its arguments, within ``within`` seconds."""
    limit = time.monotonic() + within
    while time.monotonic() < limit:
        if not any(argument in (p.info["cmdline"] or []) for p in psutil.process_iter(["cmdline"])):
            return True
        time.sleep(0.2)
    return False


@pytest.mark.usefixtures("seatbelt")
def test_a_run_that_outlasts_its_deadline_is_ended_with_a_message_naming_it_and_what_it_last_printed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(test_run, "FOLLOW", 1.0)
    stage = stage_running(tmp_path, 'echo "reached the test that never ends"\nexec /bin/sleep 31337\n')
    began = time.monotonic()
    assert check(stage, ["tests/test_a.py"], deadline=0.05) == TIMED_OUT
    assert time.monotonic() - began < 60, "the deadline ends the wait; it does not ride to the job's limit"
    said = capsys.readouterr().out
    assert "did not end within 0.05 minutes" in said and "reached the test that never ends" in said
    assert nothing_runs("31337"), "the run that outlasted its deadline is ended, not left to run"


def test_an_agent_names_its_files_and_the_whole_run_is_the_releases_job(monkeypatch, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    assert main([]) == 4
    assert "name the test files" in capsys.readouterr().err
    job = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())["jobs"]["agent-job-suite"]
    assert job["runs-on"].startswith("macos") and "github.event_name != 'schedule'" in job["if"] and "workflow_dispatch" in job["if"]
    run = next(step["run"] for step in job["steps"] if "--deadline" in step.get("run", ""))
    assert 'scripts/ci_shards.py list --shards "$SHARDS" --index ${{ matrix.shard }}' in run
    assert '"${files[@]}"' in run and "--deadline" in run
