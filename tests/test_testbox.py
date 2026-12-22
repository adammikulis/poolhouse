"""A bare `pytest` in a coding box is the same fenced run as `poolhouse test` (`scripts/testbox.py`, called by `tests/conftest.py`). The client
that would ask the launcher is a PLUMBING script that says what it was asked and exits with a status of its own."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import testbox
from conftest import REPO

CLIENT = "import json, sys\nprint('asked ' + json.dumps(sys.argv[1:]), flush=True)\nsys.exit(7)\n"


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "checkout"
    (root / "tests" / "deep").mkdir(parents=True)
    (root / "tests" / "test_a.py").write_text("def test_here():\n    raise AssertionError('run in the box')\n")
    (root / "tests" / "conftest.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(REPO / 'scripts')!r})\n"
        "from pathlib import Path\nimport testbox\n"
        "def pytest_configure(config):\n    testbox.hand_over(config, Path(__file__).resolve().parent.parent)\n")
    return root


def words(root: Path, *arguments: str, folder: str = "") -> list[str] | None:
    return testbox.command(arguments, root / folder, root)


def test_the_line_runs_the_same_selection_from_the_root(checkout):
    assert words(checkout) == ["poolhouse", "test", "full"]
    assert words(checkout, "tests/test_a.py::test_here", "-x", "-k", "here or there") == [
        "poolhouse", "test", "full", "tests/test_a.py::test_here", "-x", "-k", "here or there"]
    assert words(checkout, "test_a.py", "--slow", "-q", folder="tests") == ["poolhouse", "test", "all", "tests/test_a.py", "-q"]
    assert words(checkout, str(checkout / "tests" / "test_a.py"), "-m", "slow") == ["poolhouse", "test", "full", "tests/test_a.py", "-m", "slow"]
    assert words(checkout, "-x", folder="tests") == ["poolhouse", "test", "full", "tests", "-x"], "a run from a folder is of that folder"
    assert words(checkout, ".") == words(checkout, str(checkout)) == ["poolhouse", "test", "full"]
    assert words(checkout, "tests/test_missing.py") == ["poolhouse", "test", "full", "tests/test_missing.py"], "the run says it is missing"


def test_the_options_the_runner_reads_otherwise_are_spelled_for_it(checkout):
    assert words(checkout, "-n", "4")[3:] == words(checkout, "-n4")[3:] == words(checkout, "--numprocesses=4")[3:] == ["-n", "4"]
    assert words(checkout, "-n", "auto", "-q")[3:] == words(checkout, "-nauto", "-q")[3:] == ["-q"]
    assert words(checkout, "--timeout", "5")[2:] == words(checkout, "--timeout=5")[2:] == ["-o", "timeout=5"]
    assert words(checkout, "--co")[2:] == ["--collect-only"]
    assert words(checkout, "-k", "tests")[2:] == ["-k", "tests"], "an option's value is no file"


def test_a_run_of_nothing_here_stays_where_it_is(checkout, tmp_path):
    (tmp_path / "scratch").mkdir()
    (tmp_path / "scratch" / "test_other.py").write_text("")
    assert words(checkout, "--help") is None and words(checkout, "--version") is None and words(checkout, "--fixtures") is None
    assert words(checkout, str(tmp_path / "scratch" / "test_other.py")) is None
    assert testbox.command([], tmp_path / "scratch", checkout) is None


@pytest.mark.parametrize("program", [[sys.executable, "-m", "pytest"], [str(Path(sys.executable).parent / "pytest")]])
def test_pytest_in_a_box_asks_the_launcher_and_exits_as_the_run_did(checkout, tmp_path, program):
    if not Path(program[0]).exists():
        pytest.skip("this interpreter has no pytest program beside it")
    client = tmp_path / "client.py"
    client.write_text(CLIENT)
    env = {**os.environ, testbox.ENV: json.dumps([sys.executable, str(client), "test"]), "PYTHONPATH": ""}
    done = subprocess.run([*program, "tests/test_a.py", "-q", "-n", "2", "-p", "no:cacheprovider"], cwd=checkout, env=env, capture_output=True,
                          text=True, timeout=90, check=False)
    assert done.returncode == 7, done.stdout + done.stderr
    assert json.loads(done.stdout.split("asked ", 1)[1].splitlines()[0]) == [
        "test", "poolhouse", "test", "full", "tests/test_a.py", "-q", "-n", "2", "-p", "no:cacheprovider"]
    assert "run in the box" not in done.stdout + done.stderr


def test_outside_a_box_pytest_runs_its_tests(checkout):
    env = {name: value for name, value in os.environ.items() if name != testbox.ENV}
    done = subprocess.run([sys.executable, "-m", "pytest", "tests/test_a.py", "-q", "-p", "no:cacheprovider"], cwd=checkout, env=env,
                          capture_output=True, text=True, timeout=90, check=False)
    assert done.returncode == 1 and "run in the box" in done.stdout, done.stdout + done.stderr


def test_this_projects_pytest_hands_over_as_it_starts():
    source = (REPO / "tests" / "conftest.py").read_text(encoding="utf-8")
    assert "def pytest_configure(config):\n    testbox.hand_over(config, REPO)" in source
