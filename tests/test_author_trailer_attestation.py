"""author-trailer and weakened-assertions together: the commit hook leaves a second reviewer's empty attestation without an
`Author-agent:` line, and still writes one on everything its agent authors. A real node, real git and the real commit-msg hook."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse.board import place

pytest_plugins = ["node_kit"]
HOOKS = Path(__file__).resolve().parent.parent / "scripts" / "hooks"
GUARD = "tests/test_x_guard.py"


@pytest.fixture
def world(tmp_path, monkeypatch, workspace_node):
    """A branch on which `writer` weakened a guard test, committed through the commit-msg hook, and a `reviewer`."""
    where, hooks = tmp_path / "r", tmp_path / "hooks"
    (where / "tests").mkdir(parents=True)
    hooks.mkdir()
    (hooks / "commit-msg").symlink_to(HOOKS / "commit-msg")
    monkeypatch.delenv("POOLHOUSE_BOARD", raising=False)

    def sh(who, *args, ok=True):
        name = who.name if who else "base"
        env = {**(workspace_node.env(who) if who else os.environ), "CLAUDECODE": "1", "PYTHON": sys.executable,
               "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": f"{name}@example.invalid", "GIT_COMMITTER_NAME": name,
               "GIT_COMMITTER_EMAIL": f"{name}@example.invalid"}
        done = subprocess.run(args, cwd=where, env=env, text=True, capture_output=True, timeout=120, check=False)
        assert not ok or done.returncode == 0, (args, done.stdout, done.stderr)
        return done

    sh(None, "git", "init", "-q", "-b", "dev")
    (where / GUARD).write_text("def test_denied():\n    assert deny()\n    assert other()\n")
    sh(None, "git", "add", GUARD)
    sh(None, "git", "commit", "-qm", "base")
    sh(None, "git", "config", "core.hooksPath", str(hooks))
    workspace_node.board = place.resolve(workspace_node.client, where)
    writer, reviewer = workspace_node.member("at-writer"), workspace_node.member("at-reviewer")
    sh(writer, "git", "checkout", "-qb", "work")
    (where / GUARD).write_text("def test_denied():\n    assert deny()\n")
    sh(writer, "git", "add", GUARD)
    sh(writer, "git", "commit", "-qm", "chore: weaken")

    def authors(rev="HEAD"):
        body = sh(None, "git", "log", "-1", "--format=%B", rev).stdout
        return [line.split(":", 1)[1].strip() for line in body.splitlines() if line.startswith("Author-agent:")]

    def attest(who, *extra, named=None):
        sh(who, "git", "commit", "-q", "--allow-empty", *extra, "-m", f"chore: attest\n\nReviewed-by-second: {(named or who).name}")

    def accepted():
        return sh(None, sys.executable, str(HOOKS / "weakened-assertions"), "--against", "dev", ok=False).returncode == 0

    assert authors() == [writer.name]
    return SimpleNamespace(where=where, sh=sh, writer=writer, reviewer=reviewer, authors=authors, attest=attest, accepted=accepted)


def test_a_reviewers_empty_attestation_gets_no_author_line_and_is_accepted(world):
    world.attest(world.reviewer)
    assert world.authors() == []
    assert world.accepted()
    world.attest(world.reviewer, "--amend")
    assert world.authors() == [] and world.accepted(), "amending the empty commit keeps it an attestation"


def test_the_author_of_a_change_is_still_refused_as_second_reviewer(world):
    world.attest(world.writer)
    assert world.authors() == [world.writer.name] and not world.accepted()
    world.sh(None, "git", "reset", "-q", "--hard", "HEAD^")
    # an earlier commit of the range is enough, whatever HEAD names
    (world.where / "notes.md").write_text("x\n")
    world.sh(world.reviewer, "git", "add", "notes.md")
    world.sh(world.reviewer, "git", "commit", "-qm", "chore: notes")
    world.attest(world.writer)
    assert not world.accepted()
    world.sh(None, "git", "reset", "-q", "--hard", "HEAD~2")
    world.attest(world.reviewer)
    assert world.accepted()


def test_an_amend_of_its_own_change_keeps_the_author_line(world):
    world.attest(world.writer, "--amend")
    assert world.authors() == [world.writer.name]
    world.attest(world.writer, "--amend", "--reset-author")
    assert world.authors() == [world.writer.name] and not world.accepted()
    world.attest(world.reviewer)
    assert world.authors() == [] and world.accepted()


def test_an_amend_of_anothers_change_is_no_attestation_and_keeps_an_author_line(world):
    world.attest(world.reviewer, "--amend")
    assert world.authors() == [world.reviewer.name] and not world.accepted()
    world.sh(None, "git", "reset", "-q", "--hard", "HEAD@{1}")
    world.attest(world.reviewer)
    assert world.authors() == [] and world.accepted()


def test_a_commit_that_changes_a_file_keeps_the_author_line(world):
    (world.where / "notes.md").write_text("x\n")
    world.sh(world.reviewer, "git", "add", "notes.md")
    world.attest(world.reviewer)
    assert world.authors() == [world.reviewer.name] and not world.accepted()
    world.sh(None, "git", "reset", "-q", "--hard", "HEAD^")
    world.attest(world.reviewer)
    assert world.authors() == [] and world.accepted()


@pytest.mark.parametrize("stopped", [False, True], ids=["merge", "merge-then-commit"])
def test_a_merge_keeps_the_author_line_even_when_it_changes_no_file(world, stopped):
    world.sh(None, "git", "branch", "side", "dev")
    said = f"chore: merge\n\nReviewed-by-second: {world.reviewer.name}"
    merge = ["git", "merge", "-q", "-s", "ours", "--no-ff", "side"]
    # a commit of its own on the side, so there is something to merge
    world.sh(None, "git", "checkout", "-q", "side")
    world.sh(None, "git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "--allow-empty", "-m", "side")
    world.sh(None, "git", "checkout", "-q", "work")
    if stopped:
        world.sh(world.reviewer, *merge, "--no-commit")
        world.sh(world.reviewer, "git", "commit", "-qm", said)
    else:
        world.sh(world.reviewer, *merge, "-m", said)
    assert world.authors() == [world.reviewer.name] and not world.accepted()
    world.sh(None, "git", "reset", "-q", "--hard", "HEAD^")
    world.attest(world.reviewer)
    assert world.authors() == [] and world.accepted()


def test_an_empty_commit_naming_another_agent_keeps_the_author_line(world):
    world.attest(world.reviewer, named=world.writer)
    assert world.authors() == [world.reviewer.name] and not world.accepted()
    world.attest(world.reviewer)
    assert not world.accepted(), "the earlier line stays in the range"
    world.sh(None, "git", "reset", "-q", "--hard", "HEAD~2")
    world.attest(world.reviewer)
    assert world.accepted()
