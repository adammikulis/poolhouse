"""The commit hooks report what the quality checks find and let the commit through; the pull request's checks decide it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOOKS = REPO / "scripts" / "hooks"
SITE = "def g():\n    try:\n        pass\n    except Exception:\n        pass\n"
GUARD = "tests/test_x_guard.py"


class Project:
    """A repository with the real pre-commit and commit-msg hooks installed and a home of its own."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "project"
        self.root.mkdir()
        home = tmp_path / "home"
        home.mkdir()
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith(("NAMES_", "SKIP_"))}, "HOME": str(home),
                    "XDG_CONFIG_HOME": str(home / "c"), "PYTHON": sys.executable, "GIT_AUTHOR_NAME": "t",
                    "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "CLAUDECODE": "1"}
        self.git("init", "-q", "-b", "dev")
        for name in ("pyproject.toml", "contracts/glossary-rules.toml", "contracts/glossary-allowlist.toml"):
            self.write(name, (REPO / name).read_text(encoding="utf-8"))
        self.write("budgets.json", '{"broad-excepts": 0}\n')
        self.write(GUARD, "def test_denied():\n    assert deny()\n    assert other()\n")
        self.git("commit", "-qm", "base", "--no-verify")
        self.git("checkout", "-qb", "work")
        for hook in ("pre-commit", "commit-msg"):
            (self.root / ".git" / "hooks" / hook).symlink_to(HOOKS / hook)

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(args, cwd=self.root, env=self.env, text=True, capture_output=True, check=False)

    def git(self, *args: str) -> None:
        done = self.run("git", *args)
        assert done.returncode == 0, (args, done.stderr)

    def write(self, name: str, text: str) -> None:
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")
        self.git("add", name)

    def check(self, name: str) -> subprocess.CompletedProcess:
        return self.run(sys.executable, str(HOOKS / name), "--against", "dev")


@pytest.fixture
def project(tmp_path) -> Project:
    return Project(tmp_path)


def test_a_commit_that_grows_a_budget_goes_through_and_says_so(project) -> None:
    project.write("src/poolhouse/b.py", SITE)
    done = project.run("git", "commit", "-qm", "half done")
    assert done.returncode == 0, done.stderr
    assert "broad-excepts gains 1 site" in done.stderr and "reported, not refused" in done.stderr


def test_a_commit_that_raises_a_budget_number_goes_through_and_the_pull_request_check_fails(project) -> None:
    project.write("budgets.json", '{"broad-excepts": 5}\n')
    done = project.run("git", "commit", "-qm", "raises")
    assert done.returncode == 0, done.stderr
    assert "reported, not refused" in done.stderr
    assert project.check("budgets-only-fall").returncode == 1


def test_a_commit_that_weakens_a_guard_test_goes_through_and_the_pull_request_check_fails(project) -> None:
    project.write(GUARD, "def test_denied():\n    assert deny()\n")
    done = project.run("git", "commit", "-qm", "weakens")
    assert done.returncode == 0, done.stderr
    assert "1 fewer assertions" in done.stderr and "reported, not refused" in done.stderr
    assert project.check("weakened-assertions").returncode == 1


def test_a_data_file_still_stops_a_commit(project) -> None:
    project.write("datasets/new.json", "{}")
    assert project.run("git", "commit", "-qm", "data").returncode != 0


def test_the_pull_request_gates_job_runs_all_three_checks() -> None:
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = workflow[workflow.index("\n  gates:\n"):workflow.index("\n  affected:\n")]
    for command in ("python scripts/budgets\n", 'budgets-only-fall --against "$BASE"', 'weakened-assertions --against "$BASE"'):
        assert command in job, command
    assert "fetch-depth: 0" in job and "continue-on-error" not in job
    assert '"gates"' in (REPO / "scripts" / "dev-branch-rule").read_text(encoding="utf-8")
