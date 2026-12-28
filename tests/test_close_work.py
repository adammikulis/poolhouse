"""`scripts/close-work` on real git, and the harness events that start the tidy by themselves."""

from __future__ import annotations

import io
import json
import os
import runpy
import shutil
import subprocess
import sys

import pytest
from close_work_kit import DEV, ENV, REPO, Project, commit, end, git, gone, orphan, stand_ins

from poolhouse import agent_job_tree, tidy, trees
from poolhouse.workspace import codex_hooks

HOOKS = REPO / "scripts" / "hooks"
SCRIPT = ("import os, runpy, sys\n"
          "sys.path.insert(0, sys.argv[2]); sys.path.insert(0, os.path.dirname(sys.argv[2]) + '/tests')\n"
          "import close_work_kit\n"
          "from poolhouse.serve import process\n"
          "process.working_directories = close_work_kit.visible\n"
          "script = sys.argv[1]; sys.argv = [script, *sys.argv[3:]]\n"
          "runpy.run_path(script, run_name='__main__')\n")
"""scripts/close-work as a command, with the processes whose directory cannot be read left out of its listing."""


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_LOG", str(tmp_path / "checks.log"))
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path / "hookstate"))
    return stand_ins(tmp_path / "bin", monkeypatch)


def close(project, cwd, *args: str, **env: str) -> subprocess.CompletedProcess:
    environment = {**ENV, **{k: os.environ[k] for k in ("PATH", "CHECK_LOG", "POOLHOUSE_HOOK_STATE")},
                   "PYTHONPATH": str(REPO / "src"), **env}
    environment.pop("POOLHOUSE_WORKSPACE_AGENT", None)
    environment.update(env)
    return subprocess.run([sys.executable, "-c", SCRIPT, str(REPO / "scripts" / "close-work"), str(REPO / "src"), *args],
                          cwd=cwd, env=environment, capture_output=True, text=True, timeout=120, check=False)


def checks(tmp_path) -> str:
    log = tmp_path / "checks.log"
    return log.read_text() if log.exists() else ""


def test_close_work_runs_the_checks_states_what_is_open_and_keeps_unlanded_work(project, stubs, tmp_path):
    path = project.work("feature", push=False)
    (path / "app" / "target").mkdir(parents=True)
    (path / "app" / "target" / "out").write_text("x")
    done = close(project, path)
    assert done.returncode == 3, done.stdout + done.stderr
    assert "affected_push.py" in checks(tmp_path) and "testrun.py gate" in checks(tmp_path)
    assert "1 commit not pushed" in done.stdout and f"1 commit not on origin/{DEV}" in done.stdout
    assert path.exists() and "feature" in project.branches() and not (path / "app" / "target").exists()
    assert str(path.resolve()) in trees.finished(project.root), "the merge later removes it by itself"


def test_close_work_names_uncommitted_files_and_does_not_finish_the_tree(project, stubs):
    path = project.landed("half")
    (path / "note").write_text("unsaved")
    done = close(project, path)
    assert done.returncode == 3 and "note" in done.stdout and (path / "note").read_text() == "unsaved"
    assert not trees.finished(project.root)


def test_close_work_fails_when_a_check_fails(project, stubs):
    path = project.work("broken")
    done = close(project, path, CHECK_STATUS="1")
    assert done.returncode == 1 and "failed" in done.stdout and path.exists()


def test_close_work_removes_a_landed_tree_its_claims_and_both_branches(project, stubs, tmp_path, monkeypatch):
    path = project.landed("feature")
    claim = {"kind": "worktree", "key": str(path.resolve()), "owner": "claude-me"}
    log = stand_ins(tmp_path / "bin", monkeypatch, claims=(claim,))
    done = close(project, path, POOLHOUSE_WORKSPACE_AGENT="claude-me")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not path.exists() and "feature" not in project.branches() and "feature" not in project.remote_branches()
    assert f"release worktree {path.resolve()}" in log.read_text()
    assert checks(tmp_path) == "", "development holds every commit, so there is nothing to test"


def test_close_work_in_a_harness_locked_tree_leaves_the_removal_to_the_stop(project, stubs):
    path = project.landed("agent-self")
    project.harness_lock(path)
    done = close(project, path)
    assert done.returncode == 0 and path.exists() and "when this agent stops" in done.stdout, done.stdout + done.stderr
    assert not trees.finished(project.root), "another event's tidy must not take the tree of an agent that still runs"


def test_close_work_leaves_a_tree_another_agent_claims(project, stubs, tmp_path, monkeypatch):
    path = project.landed("theirs")
    claim = {"kind": "worktree", "key": str(path.resolve()), "owner": "claude-other"}
    log = stand_ins(tmp_path / "bin", monkeypatch, claims=(claim,))
    done = close(project, project.root, str(path), POOLHOUSE_WORKSPACE_AGENT="claude-me")
    assert done.returncode == 3 and path.exists() and "claude-other holds" in done.stdout, done.stdout + done.stderr
    assert "release" not in log.read_text() and "theirs" in project.branches()
    assert not trees.finished(project.root), "a tree another agent holds must not be marked for the tidy to take"


def test_close_work_does_not_finish_a_tree_another_process_works_in(project, stubs):
    path = project.landed("busy")
    left = orphan(path, {name: value for name, value in os.environ.items() if not name.startswith("PYTEST")})
    try:
        done = close(project, project.root, str(path))
        assert done.returncode == 3 and path.exists() and not gone(left), done.stdout + done.stderr
        assert not trees.finished(project.root), "a tree in use must not be marked for the tidy to take"
    finally:
        end(left)


def test_close_work_from_outside_stops_nothing_in_a_tree_with_unlanded_work(project, stubs):
    path = project.work("theirs")
    left = orphan(path)   # a test's, by the variables it inherited
    try:
        done = close(project, project.root, str(path))
        assert path.exists() and not gone(left), done.stdout + done.stderr
    finally:
        end(left)


def test_close_work_from_outside_leaves_a_running_helpers_locked_tree(project, stubs):
    path = project.landed("agent-running")
    (path / "app" / "target").mkdir(parents=True)
    (path / "app" / "target" / "out").write_text("x")
    project.harness_lock(path)
    done = close(project, project.root, str(path))
    assert done.returncode == 3 and path.exists() and "locked" in done.stdout
    assert (path / "app" / "target" / "out").exists(), "nothing of a running helper's tree is touched"


def hook(name: str, monkeypatch) -> dict:
    monkeypatch.syspath_prepend(str(HOOKS))
    return runpy.run_path(str(HOOKS / name))


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(tidy, "start", lambda root, *a, **k: calls.append(str(root)) or True)
    return calls


def test_a_subagents_stop_marks_its_tree_finished_and_starts_the_tidy(project, stubs, started, monkeypatch):
    path = project.landed("agent-abc123")
    module = hook("claude-subagent-stop", monkeypatch)
    event = {"hook_event_name": "SubagentStop", "agent_id": "abc123", "cwd": str(path)}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    assert module["main"]() == 0
    assert str(path.resolve()) in trees.finished(project.root) and started


def test_a_subagents_start_takes_the_finished_mark_away(project, stubs, started, monkeypatch):
    path = project.landed("agent-abc123")
    trees.finish(project.root, path)
    monkeypatch.syspath_prepend(str(HOOKS))
    import tree_events

    tree_events.resumed({"agent_id": "abc123", "cwd": str(path)})
    assert not trees.finished(project.root)
    assert "tree_events.resumed(event)" in (HOOKS / "claude-subagent-start").read_text()


def test_a_merge_command_starts_the_tidy_and_other_commands_do_not(project, stubs, started, monkeypatch):
    module = hook("claude-tree-merged", monkeypatch)
    for command in ("git status", "gh pr merge 7 --merge"):
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(project.root)}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
        assert module["main"]() == 0
    assert started == [str(project.root)]


def test_a_codex_stop_starts_the_tidy(project, started):
    event = {"hook_event_name": "Stop", "cwd": str(project.root)}
    assert codex_hooks.completion(event) == {} and started == [str(project.root)]


def test_the_end_of_a_local_agent_job_starts_the_tidy(project, started):
    folder, branch = agent_job_tree.made(str(project.root), "agent-aaaaaa")
    record = type("Record", (), {"name": "agent-aaaaaa", "workdir": folder, "source": str(project.root), "branch": branch,
                                 "commit": git(project.root, "rev-parse", "HEAD"), "task": "t", "lead": "lead"})()
    agent_job_tree.settled(record, "failed")
    assert started == [str(project.root)]


def test_a_git_merge_starts_the_tidy(project, tmp_path):
    log = tmp_path / "python.log"
    stand_in = tmp_path / "python"
    stand_in.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\n")
    stand_in.chmod(0o755)
    copied = tmp_path / "hooks" / "post-merge"
    copied.parent.mkdir()
    shutil.copyfile(HOOKS / "post-merge", copied)
    commit(project.root, "advance")
    done = subprocess.run(["/bin/sh", str(copied), "0"], cwd=project.root, env={**ENV, "PYTHON": str(stand_in)},
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "-m poolhouse.tidy --background" in log.read_text()


def test_the_skill_only_invokes_the_command_and_claude_is_pointed_at_it_without_a_link():
    skill = REPO / ".agents" / "skills" / "close-work" / "SKILL.md"
    pointer = REPO / ".claude" / "skills" / "close-work" / "SKILL.md"
    assert not pointer.parent.is_symlink() and not pointer.is_symlink(), "the wheel build refuses a link (poolhouse.safenames)"
    assert pointer.read_text().split("---\n")[1] == skill.read_text().split("---\n")[1], "one name and description for both"
    assert ".agents/skills/close-work/SKILL.md" in pointer.read_text() and "scripts/close-work" in skill.read_text()
    assert not (REPO / ".agents" / "skills" / "worktree-cleanup").exists()


def test_close_work_installs_the_hooks_that_start_the_tidy_and_says_a_failed_one(project, stubs):
    path = project.landed("agent-unhooked")
    (project.root / "scripts" / "install-hooks.py").write_text(
        "import pathlib, subprocess\n"
        "subprocess.run(['git', 'config', '--local', 'poolhouse.hooks.repository', str(pathlib.Path('.git').resolve())], check=True)\n")
    git(project.root, "config", "--local", "--unset", tidy.SCOPE)
    (project.root / ".git" / tidy.FAILED).write_text("then: it broke")
    done = close(project, path)
    assert tidy.scoped(project.root), done.stdout + done.stderr
    assert "installed the git hooks" in done.stdout and "it broke" in done.stdout and done.returncode == 3
