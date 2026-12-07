"""What the tests of `poolhouse-agent` share: a real node with a project and a lead session, and a `detach` that records instead of running.

    pytest_plugins = ["node_kit", "agent_task_kit"]
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from harness_kit import checkouts

from poolhouse import agent_task_store as store, agent_tasks, caller, jobs, node_launch
from poolhouse.board import place, session


@pytest.fixture
def lead_node(workspace_node, tmp_path, monkeypatch):
    """A node, a project checkout it knows, and a lead session whose native id the command's environment names."""
    for key in (*caller.AGENT_MARKERS, session.AGENT_ENV, session.TOKEN_ENV, session.SUBAGENT_ENV, "POOLHOUSE_SESSION_ID",
                "POOLHOUSE_SESSION_HARNESS", "CODEX_THREAD_ID", place.BOARD_ENV):
        monkeypatch.delenv(key, raising=False)
    project = checkouts(tmp_path / "work").primary
    workspace_node.board = place.resolve(workspace_node.client, project)
    lead = workspace_node.member("lead-main")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", lead.session)
    monkeypatch.setattr(node_launch, "default_state", lambda: workspace_node.state)
    monkeypatch.delenv("POOLHOUSE_AUTHORITY_FLOOR", raising=False)
    monkeypatch.chdir(project)
    return workspace_node, lead, project


@pytest.fixture
def detached(monkeypatch):
    """`jobs.detach` as a record of what it was asked to run: the "process" is a sleeping child, no module runs and nothing leases a model."""
    asked: list[dict] = []
    children: list[subprocess.Popen] = []

    def fake(module, argv, **more):
        asked.append({"module": module, "argv": list(argv), "same_interpreter": more["same_interpreter"]})
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        children.append(child)
        jobs.record(more["kind"], pid=child.pid, argv=argv, log=str(more["log"]), home=more["home"])
        return jobs.Detached(pid=child.pid, log=more["log"], command=(module, *argv), started="now")

    monkeypatch.setattr(agent_tasks.jobs, "detach", fake)
    yield asked
    for child in children:
        child.kill()
        child.wait()


def said(capsys) -> str:
    seen = capsys.readouterr()
    return seen.out + seen.err


def started(*words: str, checked: bool = False, tree: bool = False, resumes: int = 0) -> int:
    """`poolhouse-agent start` on ``words``; unless ``checked``, of one attempt (``resumes`` more where it is broken off) with no self-check,
    which is what a test of a single run reads; unless ``tree``, editing the project folder itself, which is where the tests of a run read what it
    changed."""
    plain = () if checked else ("--no-review", "--resumes", str(resumes))
    return agent_tasks.main(["start", *words, *plain, *(() if tree else ("--in-place",))])


def agent_names(node, lead):
    return [a.name for a in node.session(lead).agents() if a.parent == lead.name]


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


def written(folder):
    Path(folder, "made.py").write_text("x = 1\n")
    Path(folder, "unnamed.py").write_text("written by a shell command no tool call names\n")


def run_one(node, lead, project, **kwargs):
    assert started("--task", "add made.py", "--project", str(project), "--edit", checked=True, tree=True) == 0
    [name] = agent_names(node, lead)
    return name, store.load(name)


def kept(project, base, branch):
    """The files ``branch`` holds that ``base`` does not."""
    return git(project, "diff", "--name-only", f"{base}..{branch}").split()


