"""An agent that edits a git project works on a worktree and branch of its own, which the launcher makes and commits to, and keeps while the branch holds work; the session
that started it is left the branch to review and is woken when it ends or asks. However the run ends (done, rejected, failed, stopped or killed),
what it changed is kept on that branch, or stays in the worktree where it cannot be committed.

PLUMBING ONLY: no model is served and no OpenCode runs. The board, the store and git are real. `converse` is replaced by a function that writes the
files a run would have written and says in every word it returns that it is `[CANNED RESPONSE, NOT A MODEL]`.
"""

from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path

import agent_job_kit
import pytest
from agent_job_kit import agent_names, came_of, killed, said, started
from runs_kit import CANNED, WRITTEN, git, kept, run_one, written

from poolhouse import (
    agent_job_record,
    agent_job_review,
    agent_job_run,
    agent_job_tree,
    agent_jobs,
    harness,
    home,
    job_cli,
    jobs,
    runtime_git,
)

pytest_plugins = ["node_kit", "agent_job_kit", "runs_kit"]


SLOW_TO_STOP = """import pathlib, signal, sys, time
def asked(*_):
    pathlib.Path({asked!r}).touch()
    while not pathlib.Path({release!r}).exists():
        time.sleep(0.02)
    sys.exit(143)
signal.signal(signal.SIGTERM, asked)
pathlib.Path({ready!r}).touch()
time.sleep(300)
"""
"""A runner stand-in that, told to stop, goes on (as one committing its changes does) until the test lets it go."""


DEAF = """import pathlib, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path({ready!r}).touch()
time.sleep(300)
"""
"""A runner stand-in that does not end when told to."""


def until(path):
    deadline = time.time() + 60
    while not path.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert path.exists(), path


def checkout(project):
    """What of the lead's checkout an agent must leave as it was."""
    return (git(project, "rev-parse", "HEAD"), git(project, "branch", "--show-current"), git(project, "status", "--porcelain"),
            (project / ".git" / "config").read_bytes())


def working(monkeypatch, *, accepted=True, fails=False, stopped=False):
    """A run that changes files in its worktree and ends as asked."""
    def converse(rec, _bridge, _mine):
        written(rec.workdir)
        if fails:
            raise RuntimeError("PLUMBING: the run failed")
        if stopped:
            raise SystemExit(143)
        return harness.Answer(text=f"{CANNED} done", spent=harness.Usage(turns=1), review=agent_job_review.Outcome(accepted, 1, 3))

    monkeypatch.setattr(agent_job_run, "converse", converse)


def test_an_accepted_change_is_committed_by_name_to_a_branch_left_for_the_lead_and_the_worktree_is_kept(leading, monkeypatch, capsys):
    node, lead, project = leading
    before = checkout(project)
    working(monkeypatch)
    name, rec = run_one(node, lead, project)
    assert rec.branch == f"agent/{name}" and Path(rec.workdir) == project.parent / f"{project.name}-{name}" and Path(rec.workdir).is_dir()
    assert rec.source == str(project) and "1 uncommitted file(s)" in said(capsys)
    assert not (Path(rec.workdir) / "draft.txt").exists()
    assert agent_job_run.run(name) == 0, agent_job_record.result(name)
    row = came_of(name)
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
    assert job_cli.main(["grade", name, "correct", "--critique", "reviewed the branch", "--check", "git show => two files"]) == 0
    assert [(each["kind"], each["grader"]) for each in agent_job_record.graded(name)["grades"]] == [("grade", lead.name)]
    assert agent_job_record.graded(name)["run"]["tree"]["commit"] == sha


@pytest.mark.parametrize("how", ["rejected", "failed", "signalled", "never-ran"])
def test_a_run_that_is_not_accepted_keeps_its_changes_on_its_branch(leading, monkeypatch, capsys, how):
    node, lead, project = leading
    before = checkout(project)
    working(monkeypatch, accepted=False, fails=how == "failed", stopped=how == "signalled")
    name, rec = run_one(node, lead, project)
    capsys.readouterr()
    if how == "never-ran":   # the runner is gone before it could settle anything: `stop` does it
        written(rec.workdir)
        assert job_cli.main(["stop", name]) == 0
        detail = said(capsys)
    else:
        assert agent_job_run.run(name) == 1
        row = came_of(name)
        state = "stopped" if how == "signalled" else how
        assert row["state"] == state and row["tree"] == {"branch": rec.branch, "commit": git(project, "rev-parse", rec.branch)}, row
        detail = row["detail"]
    assert f"kept on branch {rec.branch}" in detail, detail
    assert kept(project, before[0], rec.branch) == WRITTEN and git(project, "show", f"{rec.branch}:made.py") == "x = 1"
    assert Path(rec.workdir, "made.py").exists() and checkout(project) == before and not (project.parent / "hook-ran").exists()


def test_a_run_that_changed_nothing_leaves_no_worktree_and_no_branch(leading, capsys):
    node, lead, project = leading
    name, rec = run_one(node, lead, project)
    assert job_cli.main(["stop", name]) == 0
    assert not Path(rec.workdir).exists() and git(project, "branch", "--list", "agent/*") == ""


def test_a_killed_run_has_its_changes_on_its_branch_at_the_next_look_and_nothing_is_removed(leading, monkeypatch, capsys):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    agent_job_record.set_phase(name, "working")
    killed(name)   # the runner was killed: no result, no settling
    capsys.readouterr()
    assert job_cli.main(["result", name]) == 1
    told = said(capsys)
    sha = git(project, "rev-parse", rec.branch)
    assert kept(project, base, rec.branch) == WRITTEN and sha in told, told
    assert Path(rec.workdir, "made.py").exists(), "a look removes nothing"
    assert job_cli.main(["status", name]) == 0 and git(project, "rev-parse", rec.branch) == sha, "looked at again, nothing more is committed"
    assert job_cli.main(["stop", name]) == 0
    assert git(project, "rev-parse", rec.branch) == sha and Path(rec.workdir, "made.py").exists()


@pytest.mark.parametrize("where", ["on-its-branch", "detached", "another-branch", "diverged"])
def test_commits_the_agent_job_made_itself_are_never_lost(leading, where):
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
    assert job_cli.main(["stop", name]) == 0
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
    assert job_cli.main(["stop", name]) == 0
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
    assert job_cli.main(["stop", name]) == 0
    if state == "ignored-bare":
        assert (tree / "nested" / "refs" / "heads" / "unique").read_text().strip() == git(nested, "rev-parse", "HEAD")
    else:
        assert (tree / "nested" / "held.txt").read_text() == "uncommitted work\n"
    assert rec.workdir in said(capsys)


def test_a_worktree_git_cannot_commit_is_left_as_it_is(leading, monkeypatch, capsys):
    node, lead, project = leading
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    real = agent_job_tree.agent_job_candidate.git

    def failing(folder, *words, **more):
        if {"commit", "commit-tree"} & set(words):
            raise ValueError("PLUMBING: git cannot commit")
        return real(folder, *words, **more)

    monkeypatch.setattr(agent_job_tree.agent_job_candidate, "git", failing)
    capsys.readouterr()
    assert job_cli.main(["stop", name]) == 0
    assert Path(rec.workdir, "made.py").exists() and git(project, "branch", "--list", rec.branch).endswith(rec.branch)
    told = said(capsys)
    assert "could not be committed" in told and rec.workdir in told, told


def test_in_place_is_for_a_linked_worktree_and_an_agent_job_that_only_reads_makes_none(leading, capsys):
    node, lead, project = leading
    before = checkout(project)
    assert started("--task", "edit the lead's checkout", "--project", str(project), "--edit") != 0
    assert "primary checkout" in said(capsys) and agent_names(node, lead) == [] and checkout(project) == before
    linked = project.parent / "linked"
    git(project, "worktree", "add", "-q", "-b", "mine", str(linked))
    assert started("--task", "edit here", "--project", str(linked), "--edit") == 0
    assert started("--task", "read", "--project", str(project), tree=True) == 0
    records = [agent_job_record.load(name) for name in agent_names(node, lead)]
    assert sorted((each.branch, each.workdir == each.source) for each in records) == [("", True), ("", True)], records
    assert git(project, "branch", "--list", "agent/*") == ""


def another_accounts(monkeypatch, tmp_path, *trusted):
    """Every git sees a repository another account owns (git's own test switch), and the account's settings trust the folders ``trusted``."""
    settings = tmp_path / "account.gitconfig"
    settings.write_text("[safe]\n" + "".join(f"\tdirectory = {each.as_posix()}\n" for each in trusted), encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    real = runtime_git.environment
    monkeypatch.setattr(runtime_git, "environment", lambda **kw: {**real(**kw), "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"})


def test_a_checkout_another_account_owns_and_this_one_trusts_gives_the_agent_job_its_worktree(leading, monkeypatch, tmp_path):
    node, lead, project = leading
    before = checkout(project)
    another_accounts(monkeypatch, tmp_path, project)
    assert started("--task", "add made.py", "--project", str(project), "--edit", tree=True) == 0
    [rec] = [agent_job_record.load(name) for name in agent_names(node, lead)]
    assert rec.branch == f"agent/{rec.name}" and Path(rec.workdir) != project and rec.commit == before[0], rec
    assert checkout(project) == before


def test_a_checkout_git_cannot_read_starts_no_agent_job_rather_than_let_it_write_there(leading, monkeypatch, capsys, tmp_path):
    node, lead, project = leading
    another_accounts(monkeypatch, tmp_path)
    assert started("--task", "add made.py", "--project", str(project), "--edit", tree=True) != 0
    assert "git cannot read" in said(capsys) and agent_names(node, lead) == []


def test_an_edit_started_in_a_folder_of_a_checkout_is_made_in_a_worktree_of_the_checkout(leading):
    node, lead, project = leading
    (project / ".git" / "hooks" / "pre-commit").unlink()
    (project / "sub").mkdir()
    (project / "sub" / "kept.py").write_text("x = 1\n", encoding="utf-8")
    git(project, "add", "sub/kept.py")
    git(project, "commit", "-qm", "a folder")
    assert started("--task", "add made.py", "--project", str(project / "sub"), "--edit", tree=True) == 0
    [rec] = [agent_job_record.load(name) for name in agent_names(node, lead)]
    assert rec.source == str(project) and rec.branch and project not in (Path(rec.workdir), *Path(rec.workdir).parents), rec
    (project / ".gitignore").write_text("scratch/\n", encoding="utf-8")
    (project / "scratch").mkdir()
    assert agent_job_tree.root_of(str(project / "scratch")) == str(project / "scratch"), "an ignored folder is no part of the checkout"


@pytest.mark.parametrize("above", [False, True])
def test_a_repository_of_the_home_folder_or_above_it_is_not_the_checkout_of_a_folder_below(tmp_path, monkeypatch, above):
    repository = tmp_path / "users"
    house = repository / "house" if above else repository
    (house / "scratch").mkdir(parents=True)
    git(repository, "init", "-q")
    monkeypatch.setattr(home, "user_home", lambda: house)
    assert agent_job_tree.root_of(str(house / "scratch")) == str(house / "scratch"), "no worktree of somebody's dotfiles"
    assert agent_job_tree.root_of(str(repository)) == str(repository), "named itself, it is what it is"


def test_a_wait_returns_when_the_agent_job_asks_and_again_when_it_ends(leading, monkeypatch, capsys):
    node, lead, project = leading
    working(monkeypatch)
    assert started("--task", "add made.py", "--project", str(project), "--edit", checked=True, tree=True) == 0
    [name] = agent_names(node, lead)
    agent_job_record.set_phase(name, "asking", "waiting for the lead to answer message 7")
    capsys.readouterr()
    assert job_cli.main(["wait", name]) == agent_jobs.ASKS
    assert "asks you something" in said(capsys)
    assert agent_job_run.run(name) == 0
    capsys.readouterr()
    assert job_cli.main(["wait", name]) == 0
    assert "a review is waiting" in said(capsys)


@pytest.mark.skipif(sys.platform == "win32", reason="a hidden runner cannot be sent Ctrl+Break on Windows: `stop` ends it at once")
def test_stop_removes_nothing_of_a_run_that_has_not_ended(leading, tmp_path, monkeypatch, capsys):
    node, lead, project = leading
    asked, release, ready = tmp_path / "asked", tmp_path / "release", tmp_path / "ready"
    monkeypatch.setattr(agent_job_kit, "STAND_IN", SLOW_TO_STOP.format(asked=str(asked), release=str(release), ready=str(ready)))
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    agent_job_record.set_phase(name, "working")
    until(ready)
    came = []
    stopping = threading.Thread(target=lambda: came.append(job_cli.main(["stop", name])))
    stopping.start()
    try:
        until(asked)   # the runner has the signal and is not done
        assert agent_job_record.state_of(name)[0] == "working", "`wait`, `start --continue` and the backlog see a run that goes on"
        assert git(project, "rev-parse", rec.branch) == base, "nothing is committed beside a runner that still writes"
    finally:
        release.touch()
        stopping.join(120)
    assert came == [0] and agent_job_record.state_of(name)[0] == "stopped"
    assert kept(project, base, rec.branch) == WRITTEN
    assert "stopped" in [each.get("state") for each in agent_job_record.every(name) if each.get("kind") == "state"]


def test_a_stopped_run_whose_runner_is_killed_before_it_settles_has_its_changes_on_its_branch(leading, capsys):
    node, lead, project = leading
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    jobs.stop_run(agent_job_record.runner(name), reason="stopped by the lead", grace_s=0.0)   # its `stop` went before settling it
    capsys.readouterr()
    assert job_cli.main(["status", name]) == 0
    told = said(capsys)
    assert kept(project, base, rec.branch) == WRITTEN and git(project, "rev-parse", rec.branch) in told, told
    assert Path(rec.workdir, "made.py").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="a hidden runner cannot be sent Ctrl+Break on Windows: `stop` ends it at once")
def test_a_stop_after_one_cut_off_in_its_wait_ends_the_runner_and_keeps_its_work(leading, tmp_path, monkeypatch, capsys):
    node, lead, project = leading
    ready = tmp_path / "ready"
    monkeypatch.setattr(agent_job_kit, "STAND_IN", DEAF.format(ready=str(ready)))
    base = git(project, "rev-parse", "HEAD")
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    until(ready)
    waits, ends = jobs._until_gone, jobs.stop_group

    def cut_off(*_):
        raise KeyboardInterrupt   # the command's terminal or its time limit, while it waits out the grace

    monkeypatch.setattr(jobs, "_until_gone", cut_off)
    with pytest.raises(KeyboardInterrupt):
        job_cli.main(["stop", name])
    monkeypatch.setattr(jobs, "_until_gone", waits)
    monkeypatch.setattr(jobs, "stop_group", lambda target, **_: ends(target, grace_s=0.5))
    capsys.readouterr()
    assert job_cli.main(["stop", name]) == 0, said(capsys)
    assert agent_job_record.state_of(name)[0] == "stopped" and not agent_job_record.alive(name)
    assert kept(project, base, rec.branch) == WRITTEN


@pytest.mark.parametrize("ended", ["stopped", "killed"])
def test_nothing_more_is_committed_for_a_run_that_another_run_continues(leading, capsys, ended):
    node, lead, project = leading
    name, rec = run_one(node, lead, project)
    written(rec.workdir)
    if ended == "killed":
        killed(name)
    else:
        jobs.stop_run(agent_job_record.runner(name), reason="stopped by the lead", grace_s=0.0)
    assert job_cli.main(["status", name]) == 0   # what the first run left goes to its branch
    assert started("--continue", name, checked=True, tree=True) == 0
    tip = git(project, "rev-parse", rec.branch)
    Path(rec.workdir, "half_written.py").write_text("def f(:\n")   # what the second run is in the middle of
    for verb in ("status", "result", "stop"):
        job_cli.main([verb, name])
        assert git(project, "rev-parse", rec.branch) == tip, (verb, said(capsys))
    assert Path(rec.workdir, "half_written.py").exists()
