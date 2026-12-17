"""weakened-assertions: any reviewer other than the authors may attest a weakened guard test, and no author attests its own work.

Over a pull request's range the attestation is an empty commit by a reviewer's own git identity whose `Reviewed-by-second:` line names none
of the authors; over a staged commit the line names someone other than the message's `Author-agent:` names and the running agent."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HOOK = REPO / "scripts" / "hooks" / "weakened-assertions"
BEFORE = "def test_denied():\n    assert deny()\n    assert other()\n"
AFTER = "def test_denied():\n    assert deny()\n"
GUARD = "tests/test_x_guard.py"


def sh(cwd: Path, *args: str, who: str = "writer", **extra: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_AUTHOR_NAME": who, "GIT_AUTHOR_EMAIL": f"{who}@example.invalid", "GIT_COMMITTER_NAME": who,
           "GIT_COMMITTER_EMAIL": f"{who}@example.invalid", **extra}
    env.pop("POOLHOUSE_WORKSPACE_AGENT", None)
    env.update(extra)
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, check=False)


@pytest.fixture
def repo(tmp_path):
    """A repository whose base holds a guard test, and whose branch weakens it in one commit by `writer`."""
    where = tmp_path / "r"
    where.mkdir()
    sh(where, "git", "init", "-q", "-b", "dev")
    (where / "tests").mkdir()
    (where / GUARD).write_text(BEFORE)
    sh(where, "git", "add", GUARD)
    assert sh(where, "git", "commit", "-qm", "base", "--no-verify").returncode == 0
    sh(where, "git", "checkout", "-qb", "work")
    (where / GUARD).write_text(AFTER)
    sh(where, "git", "add", GUARD)
    assert sh(where, "git", "commit", "-qm", "chore: weaken\n\nAuthor-agent: agent-writer", "--no-verify").returncode == 0
    return where


def attest(where: Path, line: str, who: str, body: str = "chore: attest") -> None:
    done = sh(where, "git", "commit", "-q", "--allow-empty", "--no-verify", "-m", f"{body}\n\n{line}", who=who)
    assert done.returncode == 0, done.stderr


def check(where: Path, **extra: str) -> subprocess.CompletedProcess:
    return sh(where, sys.executable, str(HOOK), "--against", "dev", **extra)


def test_the_weakening_alone_is_reported(repo):
    done = check(repo)
    assert done.returncode == 1 and "fewer assertions" in done.stderr
    assert "empty commit" in done.stderr


def test_an_empty_commit_by_another_git_identity_naming_another_reviewer_attests(repo):
    attest(repo, "Reviewed-by-second: agent-reviewer", "reviewer")
    assert check(repo).returncode == 0


def test_the_authors_own_commit_carrying_the_line_does_not_attest(repo):
    sh(repo, "git", "commit", "-q", "--amend", "--no-verify", "-m", "chore: weaken\n\nAuthor-agent: agent-writer\nReviewed-by-second: agent-reviewer")
    assert check(repo).returncode == 1


def test_an_empty_commit_by_the_authors_git_identity_does_not_attest(repo):
    attest(repo, "Reviewed-by-second: agent-reviewer", "writer")
    assert check(repo).returncode == 1


def test_a_commit_that_changes_a_file_does_not_attest_even_by_another_identity(repo):
    (repo / "docs.md").write_text("x\n")
    sh(repo, "git", "add", "docs.md")
    done = sh(repo, "git", "commit", "-q", "--no-verify", "-m", "chore: docs\n\nReviewed-by-second: agent-reviewer", who="reviewer")
    assert done.returncode == 0, done.stderr
    assert check(repo).returncode == 1


def test_a_line_naming_an_author_agent_of_the_commits_does_not_attest(repo):
    attest(repo, "Reviewed-by-second: agent-writer", "reviewer")
    assert check(repo).returncode == 1
    attest(repo, "Reviewed-by-second: AGENT-WRITER", "reviewer")
    assert check(repo).returncode == 1


def test_a_line_naming_an_author_the_pull_request_description_names_does_not_attest(repo):
    attest(repo, "Reviewed-by-second: agent-helper", "reviewer")
    assert check(repo, PR_BODY="A change.\n\nAuthor-agent: agent-helper\n").returncode == 1
    assert check(repo, PR_BODY="A change.\n\nAuthor-agent: agent-other\n").returncode == 0


def test_a_line_naming_the_authors_git_identity_does_not_attest(repo):
    attest(repo, "Reviewed-by-second: writer", "reviewer")
    assert check(repo).returncode == 1


def test_one_valid_attestation_is_enough_among_invalid_ones(repo):
    attest(repo, "Reviewed-by-second: agent-writer", "reviewer")
    attest(repo, "Reviewed-by-second: agent-reviewer", "reviewer")
    assert check(repo).returncode == 0


def test_an_owner_order_line_is_unchanged(repo):
    sh(repo, "git", "commit", "-q", "--allow-empty", "--no-verify", "-m", "chore: x\n\nOwner-order: the owner said so")
    assert check(repo).returncode == 0


@pytest.mark.parametrize("line,agent,ok", [
    ("Reviewed-by-second: agent-reviewer\nAuthor-agent: agent-writer", "", True),
    ("Reviewed-by-second: agent-writer\nAuthor-agent: agent-writer", "", False),
    ("Reviewed-by-second: agent-me", "agent-me", False),
    ("Reviewed-by-second: agent-reviewer", "agent-me", True),
    ("Reviewed-by-second:", "", False),
    ("Reviewed-by-second: someone", "", True)])
def test_a_staged_commit_is_attested_by_a_name_that_is_not_its_own_author(repo, tmp_path, line, agent, ok):
    sh(repo, "git", "checkout", "-q", "dev")
    (repo / GUARD).write_text(AFTER)
    sh(repo, "git", "add", GUARD)
    message = tmp_path / "message"
    message.write_text(f"chore: weaken\n\n{line}\n")
    extra = {"POOLHOUSE_WORKSPACE_AGENT": agent} if agent else {}
    done = sh(repo, sys.executable, str(HOOK), "--staged", "--message", str(message), **extra)
    assert (done.returncode == 0) is ok, done.stderr


def test_a_co_authored_by_trailer_and_the_name_compares_without_case(repo):
    sh(repo, "git", "commit", "-q", "--amend", "--no-verify", "-m", "chore: weaken\n\nAuthor-agent: agent-writer\nCo-Authored-By: Second Helper <p@example.invalid>")
    attest(repo, "Reviewed-by-second: Agent-Writer", "reviewer")
    assert check(repo).returncode == 1


def test_a_co_authored_by_name_given_whole_does_not_attest(repo):
    sh(repo, "git", "commit", "-q", "--amend", "--no-verify", "-m", "chore: weaken\n\nCo-Authored-By: agent-helper <p@example.invalid>")
    attest(repo, "Reviewed-by-second: Agent-Helper", "reviewer")
    assert check(repo).returncode == 1
