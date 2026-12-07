"""No end of a run loses its work: whatever ends a run (done, not accepted, failed, a crash of the runner's own, a stop, a runner that was
killed) leaves what it changed committed on its branch AND pushed to origin under that branch's name, with its worktree kept; and the next run
of the same job (`start --continue AGENT`, which the runner's re-pick and a retry use) goes on from that branch and worktree, told what the run
before did and why it ended, and never starts over from the project's commit.

PLUMBING ONLY: no model is served and no OpenCode runs. The board, the store and git are real, and origin is a bare repository on this computer
(never the real one). `converse` is replaced by a function that writes the files a run would have written and says in every word it returns that it
is `[CANNED RESPONSE, NOT A MODEL]`.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest
from agent_task_kit import agent_names, said, started
from runs_kit import CANNED, WRITTEN, git, kept, run_one, written

from poolhouse import (
    agent_task_record as record,
    agent_task_recorder as recorder,
    agent_task_review as review,
    agent_task_run as runner,
    agent_task_store as store,
    agent_tasks as cli,
    harness,
)

pytest_plugins = ["node_kit", "agent_task_kit", "runs_kit"]


@pytest.fixture
def origin(leading):
    """The lead's project with a remote `origin`, a bare repository beside it that holds the project's commit."""
    _node, _lead, project = leading
    bare = project.parent / "origin.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    git(project, "remote", "add", "origin", str(bare))
    git(project, "push", "--quiet", "origin", "HEAD:refs/heads/base")
    return bare


def there(bare, branch):
    """The commit origin holds ``branch`` at; empty for none."""
    done = subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def ending(monkeypatch, how):
    """A run that writes its files and then ends as ``how`` says, in the words of a plumbing stand-in for the model."""
    def converse(rec, _bridge, _mine):
        written(rec.workdir)
        if how == "failed":
            raise RuntimeError("PLUMBING: the run failed")
        if how == "crashed":
            raise KeyError("PLUMBING: a fault of the runner's own")
        if how == "stopped":
            raise SystemExit(143)
        return harness.Answer(text=f"{CANNED} done", spent=harness.Usage(turns=1),
                              review=review.Outcome(how == "done", 1, 3))

    monkeypatch.setattr(runner, "converse", converse)


@pytest.mark.parametrize("how", ["done", "rejected", "failed", "crashed", "stopped"])
def test_whatever_ends_a_run_leaves_its_work_committed_pushed_and_in_its_kept_worktree(leading, origin, monkeypatch, how):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    ending(monkeypatch, how)
    name, rec = run_one(node, lead, project)
    runner.run(name)
    sha = git(project, "rev-parse", rec.branch)
    assert kept(project, base, rec.branch) == WRITTEN, "committed by name on its branch"
    assert there(origin, rec.branch) == sha, "and on origin under the branch's own name"
    assert Path(rec.workdir, "made.py").exists() and rec.workdir in git(project, "worktree", "list"), "its worktree is kept"
    assert f"pushed to origin as {rec.branch}" in store.result(name)["detail"]


def test_a_runner_that_was_killed_leaves_what_it_edited_committed_and_pushed_at_the_next_look(leading, origin, monkeypatch, capsys):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    store.set_status(name, "working")
    monkeypatch.setattr(record.jobs, "alive", lambda _kind, home: None)   # no runner is left to settle anything
    capsys.readouterr()
    assert cli.main(["result", name]) == 1
    sha = git(project, "rev-parse", rec.branch)
    assert kept(project, base, rec.branch) == WRITTEN and there(origin, rec.branch) == sha and f"pushed to origin as {rec.branch}" in said(capsys)
    assert Path(rec.workdir, "made.py").exists()


def test_the_next_run_of_the_job_goes_on_from_the_branch_and_the_worktree_and_is_told_what_happened(leading, origin, monkeypatch):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    ending(monkeypatch, "failed")
    name, rec = run_one(node, lead, project)
    runner.run(name)
    recorder.of(name).add("test", command="scripts/test all tests/test_made.py", exit=1, failed=2, passed=5, phase="work",
                                     output="PLUMBING: 2 failed in test_made.py")
    first = git(project, "rev-parse", rec.branch)
    seen = {}

    def second(rec2, _bridge, _mine):
        seen.update(files=sorted(path.name for path in Path(rec2.workdir).iterdir() if path.suffix == ".py"), task=rec2.task, branch=rec2.branch,
                    workdir=rec2.workdir, commit=rec2.commit)
        Path(rec2.workdir, "more.py").write_text("y = 2\n")
        return harness.Answer(text=f"{CANNED} done", spent=harness.Usage(turns=1), review=review.Outcome(True, 1, 3))

    monkeypatch.setattr(runner, "converse", second)
    assert started("--continue", name, "--project", str(project), tree=True, checked=True) == 0
    [name2] = [each for each in agent_names(node, lead) if each != name]
    rec2 = store.load(name2)
    assert (rec2.workdir, rec2.branch, rec2.continues, rec2.commit) == (rec.workdir, rec.branch, name, base), "the same worktree and branch, not a new one"
    assert "made.py" in rec2.task and "ended failed" in rec2.task and "PLUMBING: the run failed" in rec2.task and "2 failed in test_made.py" in rec2.task
    assert "what it changed" in rec2.task.lower() and rec2.task.count("This run continues the work of") == 1
    assert runner.run(name2) == 0
    assert {"made.py", "unnamed.py"} <= set(seen["files"]) and seen["workdir"] == rec.workdir, "it began with the work of the run before, not from the base"
    assert sorted(kept(project, base, rec.branch)) == sorted([*WRITTEN, "more.py"])
    assert git(project, "merge-base", "--is-ancestor", first, rec.branch) == "" and there(origin, rec.branch) == git(project, "rev-parse", rec.branch)


def test_a_worktree_that_is_gone_is_made_again_from_the_branch_on_origin(leading, origin, monkeypatch):
    node, lead, project = leading
    ending(monkeypatch, "failed")
    name, rec = run_one(node, lead, project)
    runner.run(name)
    git(project, "worktree", "remove", "--force", rec.workdir)
    git(project, "branch", "-D", rec.branch)   # this machine has lost both; origin has the branch
    assert not Path(rec.workdir).exists() and there(origin, rec.branch)
    monkeypatch.setattr(runner, "converse", lambda *_: harness.Answer(text=f"{CANNED} done", spent=harness.Usage(turns=1)))
    assert started("--continue", name, "--project", str(project), tree=True) == 0
    assert Path(rec.workdir, "made.py").read_text() == "x = 1\n" and git(project, "rev-parse", rec.branch) == there(origin, rec.branch)


def test_a_push_origin_refuses_is_said_and_never_forced(leading, origin, monkeypatch):
    node, lead, project = leading
    ending(monkeypatch, "failed")
    name, rec = run_one(node, lead, project)
    other = project.parent / "other"
    git(project, "worktree", "add", "--quiet", "--detach", str(other), "HEAD")
    (other / "theirs.txt").write_text("somebody else's work on that name\n")
    git(other, "add", "theirs.txt")
    git(other, "commit", "--quiet", "--no-verify", "-m", "theirs")
    git(other, "push", "--quiet", "origin", f"HEAD:refs/heads/{rec.branch}")
    theirs = there(origin, rec.branch)
    runner.run(name)
    assert there(origin, rec.branch) == theirs != git(project, "rev-parse", rec.branch), "origin's branch is never overwritten"
    assert "not pushed to origin" in store.result(name)["detail"] and "kept on the local branch" in store.result(name)["detail"]
    assert kept(project, git(project, "rev-parse", "HEAD"), rec.branch) == WRITTEN or git(project, "show", f"{rec.branch}:made.py") == "x = 1"


def test_a_run_that_changed_nothing_is_not_continued(leading, origin, capsys):
    node, lead, project = leading
    name, _rec = run_one(node, lead, project)
    assert cli.main(["stop", name]) == 0
    capsys.readouterr()
    assert started("--continue", name, "--project", str(project), tree=True) != 0
    assert "left no branch with work to continue" in said(capsys)


def test_warm_hands_start_every_argument_a_start_reads(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "start", lambda args: seen.append(args) or 0)
    assert cli.warm(argparse.Namespace(model="", edit=False)) == 0
    parsed = cli.COMMANDS.parser().parse_args(["start", "--task", "t"])
    assert set(vars(parsed)) - set(vars(seen[0])) <= {"cmd", "run"}, set(vars(parsed)) - set(vars(seen[0]))
