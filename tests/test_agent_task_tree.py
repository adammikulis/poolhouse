"""An agent that edits a git project works on a worktree and branch of its own, which the launcher makes and commits to, and keeps while the branch holds work; the session
that started it is left the branch to review and is woken when it ends or asks. However the run ends (done, rejected, failed, stopped or killed),
what it changed is kept on that branch, or stays in the worktree where it cannot be committed.

PLUMBING ONLY: no model is served and no OpenCode runs. The board, the store and git are real. `converse` is replaced by a function that writes the
files a run would have written and says in every word it returns that it is `[CANNED RESPONSE, NOT A MODEL]`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from agent_task_kit import agent_names, said, started

from poolhouse import (
    agent_task_record,
    agent_task_review,
    agent_task_run,
    agent_task_store as store,
    agent_task_tree,
    agent_tasks,
    harness,
)

pytest_plugins = ["node_kit", "agent_task_kit"]
CANNED = "[CANNED RESPONSE, NOT A MODEL]"
WRITTEN = ["made.py", "unnamed.py"]


def git(folder, *words):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *words], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def leading(lead_node, detached):
    """A lead whose checkout holds a commit, an uncommitted draft and a commit hook that would leave a mark."""
    node, lead, project = lead_node
    project = project.resolve()
    git(project, "add", "-A")
    git(project, "commit", "--allow-empty", "-m", "start")
    hook = project / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch '{project.parent / 'hook-ran'}'\nexit 1\n")
    hook.chmod(0o755)
    (project / "draft.txt").write_text("the lead's draft\n")
    return node, lead, project


def checkout(project):
    """What of the lead's checkout an agent must leave as it was."""
    return (git(project, "rev-parse", "HEAD"), git(project, "branch", "--show-current"), git(project, "status", "--porcelain"),
            (project / ".git" / "config").read_bytes())


def written(folder):
    Path(folder, "made.py").write_text("x = 1\n")
    Path(folder, "unnamed.py").write_text("written by a shell command no tool call names\n")


def working(monkeypatch, *, accepted=True, fails=False, stopped=False):
    """A run that changes files in its worktree and ends as asked."""
    def converse(rec, _bridge, _mine):
        written(rec.workdir)
        if fails:
            raise RuntimeError("PLUMBING: the run failed")
        if stopped:
            raise SystemExit(143)
        return harness.Answer(text=f"{CANNED} done", spent=harness.Usage(turns=1), review=agent_task_review.Outcome(accepted, 1, 3))

    monkeypatch.setattr(agent_task_run, "converse", converse)


def run_one(node, lead, project, **kwargs):
    assert started("--task", "add made.py", "--project", str(project), "--edit", checked=True, tree=True) == 0
    [name] = agent_names(node, lead)
    return name, store.load(name)


def kept(project, base, branch):
    """The files ``branch`` holds that ``base`` does not."""
    return git(project, "diff", "--name-only", f"{base}..{branch}").split()


def test_an_accepted_change_is_committed_by_name_to_a_branch_left_for_the_lead_and_the_worktree_is_kept(leading, monkeypatch, capsys):
    node, lead, project = leading
    before = checkout(project)
    working(monkeypatch)
    name, rec = run_one(node, lead, project)
    assert rec.branch == f"agent/{name}" and Path(rec.workdir) == project.parent / f"{project.name}-{name}" and Path(rec.workdir).is_dir()
    assert rec.source == str(project) and "1 uncommitted file(s)" in said(capsys)
    assert not (Path(rec.workdir) / "draft.txt").exists()
    assert agent_task_run.run(name) == 0, store.result(name)
    row = store.result(name)
    sha = row["tree"]["commit"]
    assert sha == git(project, "rev-parse", rec.branch) and row["tree"]["branch"] == rec.branch, row
    assert kept(project, before[0], rec.branch) == WRITTEN
    assert git(project, "log", "-1", "--format=%an %ae", rec.branch) == f"{name} {name}@poolhouse.invalid"
    assert Path(rec.workdir, "made.py").exists() and rec.workdir in git(project, "worktree", "list"), "the worktree stays until the work has landed"
    assert git(Path(rec.workdir), "status", "--porcelain") == "", "and holds nothing the branch does not"
    assert checkout(project) == before and not (project / "made.py").exists() and not (project.parent / "hook-ran").exists()
    [told] = [e for e in node.session(lead).read(inbox=True).entries if e.sender == name]
    assert told.fields["subject"] == "agent done (review waiting)"
    assert f"a review is waiting for you: branch {rec.branch} at {sha}" in told.text and "nothing was merged" in told.text and "is kept until it lands" in told.text, told.text
    assert agent_tasks.main(["grade", name, "correct", "--critique", "reviewed the branch", "--check", "git show => two files"]) == 0
    assert [(each["kind"], each["grader"]) for each in store.graded(name)["grades"]] == [("grade", lead.name)]
    assert store.graded(name)["run"]["tree"]["commit"] == sha


@pytest.mark.parametrize("how", ["rejected", "failed", "signalled", "never-ran"])
def test_a_run_that_is_not_accepted_keeps_its_changes_on_its_branch(leading, monkeypatch, capsys, how):
    node, lead, project = leading
    before = checkout(project)
    working(monkeypatch, accepted=False, fails=how == "failed", stopped=how == "signalled")
    name, rec = run_one(node, lead, project)
    capsys.readouterr()
    if how == "never-ran":   # the runner is gone before it could settle anything: `stop` does it
        written(rec.workdir)
        assert agent_tasks.main(["stop", name]) == 0
        detail = said(capsys)
    else:
        assert agent_task_run.run(name) == 1
        row = store.result(name)
        state = "stopped" if how == "signalled" else how
        assert row["state"] == state and row["tree"] == {"branch": rec.branch, "commit": git(project, "rev-parse", rec.branch)}, row
        detail = row["detail"]
    assert f"kept on branch {rec.branch}" in detail, detail
    assert kept(project, before[0], rec.branch) == WRITTEN and git(project, "show", f"{rec.branch}:made.py") == "x = 1"
    assert Path(rec.workdir, "made.py").exists() and checkout(project) == before and not (project.parent / "hook-ran").exists()


def test_a_run_that_changed_nothing_leaves_no_worktree_and_no_branch(leading, capsys):
    node, lead, project = leading
    name, rec = run_one(node, lead, project)
    assert agent_tasks.main(["stop", name]) == 0
    assert not Path(rec.workdir).exists() and git(project, "branch", "--list", "agent/*") == ""


def test_a_killed_run_has_its_changes_on_its_branch_at_the_next_look_and_nothing_is_removed(leading, monkeypatch, capsys):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    store.set_status(name, "working")
    monkeypatch.setattr(agent_task_record.jobs, "alive", lambda _kind, home: None)   # the runner was killed: no result, no settling
    capsys.readouterr()
    assert agent_tasks.main(["result", name]) == 1
    told = said(capsys)
    sha = git(project, "rev-parse", rec.branch)
    assert kept(project, base, rec.branch) == WRITTEN and sha in told, told
    assert Path(rec.workdir, "made.py").exists(), "a look removes nothing"
    assert agent_tasks.main(["status", name]) == 0 and git(project, "rev-parse", rec.branch) == sha, "looked at again, nothing more is committed"
    assert agent_tasks.main(["stop", name]) == 0
    assert git(project, "rev-parse", rec.branch) == sha and Path(rec.workdir, "made.py").exists()


@pytest.mark.parametrize("where", ["on-its-branch", "detached", "another-branch", "diverged"])
def test_commits_the_delegate_made_itself_are_never_lost(leading, where):
    node, lead, project = leading
    name, rec = run_one(node, lead, project)
    tree = Path(rec.workdir)
    if where == "detached":
        git(tree, "checkout", "--quiet", "--detach")
    if where == "another-branch":
        git(tree, "checkout", "--quiet", "-b", "side")
    (tree / "own.py").write_text("own\n")
    git(tree, "add", "own.py")
    git(tree, "commit", "--quiet", "--no-verify", "-m", "the agent's own commit")
    if where == "diverged":
        git(tree, "checkout", "--quiet", "--detach", "HEAD~1")
    (tree / "later.py").write_text("later\n")
    assert agent_tasks.main(["stop", name]) == 0
    assert git(project, "show", f"{rec.branch}:own.py") == "own"
    later = f"{rec.branch}-head" if where == "diverged" else rec.branch
    assert git(project, "show", f"{later}:later.py") == "later" and tree.exists()


def test_what_cannot_go_into_a_commit_stays_in_the_worktree(leading, capsys):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    Path(rec.workdir, ".env").write_text("PLUMBING=not-a-secret\n")
    capsys.readouterr()
    assert agent_tasks.main(["stop", name]) == 0
    assert kept(project, base, rec.branch) == WRITTEN, "no credential name goes into git"
    assert Path(rec.workdir, ".env").exists() and rec.workdir in said(capsys)


@pytest.mark.parametrize("state", ["tracked", "staged-removal", "ignored-untracked", "ignored-bare"])
def test_a_nested_checkout_with_uncommitted_work_survives_stop(leading, capsys, state):
    node, lead, project = leading
    nested = project / "nested"
    nested.mkdir()
    git(nested, "init", "-q", "-b", "main")
    (nested / "held.txt").write_text("committed\n")
    git(nested, "add", "held.txt")
    git(nested, "commit", "-q", "-m", "nested start")
    if state not in ("ignored-untracked", "ignored-bare"):
        git(project, "add", "nested")
        git(project, "commit", "--no-verify", "-q", "-m", "record nested")
    name, rec = run_one(node, lead, project)
    tree = Path(rec.workdir)
    if state == "ignored-bare":
        git(tree, "clone", "--bare", str(nested), "nested")
        (tree / "nested" / "refs" / "heads" / "unique").write_text(git(nested, "rev-parse", "HEAD") + "\n")
    else:
        shutil.copytree(nested, tree / "nested", dirs_exist_ok=True)
        (tree / "nested" / "held.txt").write_text("uncommitted work\n")
    if state == "staged-removal":
        git(tree, "rm", "--cached", "nested")
    if state != "tracked":
        exclude = Path(git(tree, "rev-parse", "--git-path", "info/exclude"))
        if not exclude.is_absolute():
            exclude = tree / exclude
        with exclude.open("a") as stream:
            stream.write("\nnested/\n")
    capsys.readouterr()
    assert agent_tasks.main(["stop", name]) == 0
    if state == "ignored-bare":
        assert (tree / "nested" / "refs" / "heads" / "unique").read_text().strip() == git(nested, "rev-parse", "HEAD")
    else:
        assert (tree / "nested" / "held.txt").read_text() == "uncommitted work\n"
    assert rec.workdir in said(capsys)


def test_a_worktree_git_cannot_commit_is_left_as_it_is(leading, monkeypatch, capsys):
    node, lead, project = leading
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    real = agent_task_tree.agent_task_candidate.git

    def failing(folder, *words, **more):
        if {"commit", "commit-tree"} & set(words):
            raise ValueError("PLUMBING: git cannot commit")
        return real(folder, *words, **more)

    monkeypatch.setattr(agent_task_tree.agent_task_candidate, "git", failing)
    capsys.readouterr()
    assert agent_tasks.main(["stop", name]) == 0
    assert Path(rec.workdir, "made.py").exists() and git(project, "branch", "--list", rec.branch).endswith(rec.branch)
    told = said(capsys)
    assert "could not be committed" in told and rec.workdir in told, told


def test_in_place_and_a_delegate_that_only_reads_make_no_worktree(leading):
    node, lead, project = leading
    assert started("--task", "edit here", "--project", str(project), "--edit") == 0
    assert started("--task", "read", "--project", str(project), tree=True) == 0
    records = [store.load(name) for name in agent_names(node, lead)]
    assert [(each.branch, each.workdir == each.source) for each in records] == [("", True), ("", True)], records
    assert git(project, "branch", "--list", "agent/*") == ""


def test_a_wait_returns_when_the_delegate_asks_and_again_when_it_ends(leading, monkeypatch, capsys):
    node, lead, project = leading
    working(monkeypatch)
    assert started("--task", "add made.py", "--project", str(project), "--edit", checked=True, tree=True) == 0
    [name] = agent_names(node, lead)
    store.set_status(name, "asking", "waiting for the lead to answer message 7")
    capsys.readouterr()
    assert agent_tasks.main(["wait", name]) == agent_tasks.ASKS
    assert "asks you something" in said(capsys)
    assert agent_task_run.run(name) == 0
    capsys.readouterr()
    assert agent_tasks.main(["wait", name]) == 0
    assert "a review is waiting" in said(capsys)
