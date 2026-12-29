"""What the tests of a run's kept work share: a lead whose checkout holds a commit, a run that writes two files, and the git to read what it left.

    pytest_plugins = ["node_kit", "agent_job_kit", "runs_kit"]
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from agent_job_kit import agent_names, started

from poolhouse import agent_job_record, runtime_git

CANNED = "[CANNED RESPONSE, NOT A MODEL]"
WRITTEN = ["made.py", "unnamed.py"]


def git(folder, *words):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *words], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def leading(lead_node, detached, monkeypatch):
    """A lead whose primary checkout holds a commit, an uncommitted draft and a commit hook that would leave a mark."""
    node, lead, worktree = lead_node
    project = runtime_git.main_worktree(worktree.resolve())
    monkeypatch.chdir(project)
    git(project, "add", "-A")
    git(project, "commit", "--allow-empty", "-m", "start")
    hook = project / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch '{project.parent / 'hook-ran'}'\nexit 1\n")
    hook.chmod(0o755)
    (project / "draft.txt").write_text("the lead's draft\n")
    return node, lead, project


def written(folder):
    Path(folder, "made.py").write_text("x = 1\n")
    Path(folder, "unnamed.py").write_text("written by a shell command no tool call names\n")


def run_one(node, lead, project, **kwargs):
    assert started("--task", "add made.py", "--project", str(project), "--edit", checked=True, tree=True) == 0
    [name] = agent_names(node, lead)
    return name, agent_job_record.load(name)


def kept(project, base, branch):
    """The files ``branch`` holds that ``base`` does not."""
    return git(project, "diff", "--name-only", f"{base}..{branch}").split()
