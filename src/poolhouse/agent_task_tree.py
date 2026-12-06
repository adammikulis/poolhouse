"""The worktree and branch of an agent that edits a git project, which the launcher makes beside it from the commit it is at, so that the lead's
checkout is never written.

However a run ends (done, rejected, failed, stopped or killed), what it changed is committed there by name, on top of whatever the agent had
committed itself, and the branch is left for the session that started the agent to review, grade and land. The worktree is removed only once the
branch holds everything git sees in it; what cannot be committed (a credential name, a nested repository, a git that fails) stays in the worktree.
A branch is removed only when nothing was changed. Nothing is merged or pushed, no hook of the repository runs and no git configuration is
written; a file git ignores is no part of the work.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path

from poolhouse import (
    agent_task_candidate,
    agent_task_record,
    agent_task_store as store,
    jobs,
    secretpaths,
    tidy,
)

__all__ = ["BRANCHES", "changed", "identity", "made", "possible", "recovered", "removed", "settled", "uncommitted"]

BRANCHES = "agent/"
"""What the name of every branch made here starts with."""
IDENTITY = "poolhouse.invalid"


def identity(name: str) -> dict[str, str]:
    """The variables that make git name agent ``name`` as the author and committer, and never a person."""
    return {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
            for field, value in (("NAME", name), ("EMAIL", f"{name}@{IDENTITY}"))}


def _head(source: str, ref: str = "HEAD") -> str:
    try:
        return agent_task_candidate.git(source, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    except (OSError, ValueError):
        return ""


def possible(source: str) -> bool:
    """Whether ``source`` is the root of a git project with a commit to start a branch from."""
    return bool(source) and os.path.lexists(Path(source) / ".git") and bool(_head(source))


def _rows(folder: str) -> list[str]:
    """Every file of the checkout ``folder`` that differs from its commit, new ones included; a nested repository is one name ending in ``/``."""
    rows = agent_task_candidate.git(folder, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").split(b"\0")
    return [os.fsdecode(row[3:]) for row in rows if len(row) > 3]


def changed(folder: str) -> list[str]:
    """The files of the checkout ``folder`` that differ from its commit, new ones included; no credential name."""
    return [name for name in _rows(folder) if not secretpaths.name_hit(name)]


def uncommitted(source: str) -> list[str]:
    """The files of ``source`` that differ from its commit, which a worktree made from that commit does not hold."""
    return changed(source)


def made(source: str, name: str) -> tuple[str, str]:
    """A new worktree of ``source`` beside it, on a new branch for agent ``name`` at the project's commit: ``(folder, branch)``."""
    root = Path(source)
    folder, branch = root.parent / f"{root.name}-{name}", f"{BRANCHES}{name}"
    agent_task_candidate.git(source, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(folder), "HEAD")
    return str(folder), branch


def removed(source: str, folder: str, branch: str, *, keep_branch: bool) -> None:
    """Remove the worktree ``folder`` and, unless ``keep_branch``, the branch; what is gone already stays gone."""
    with contextlib.suppress(OSError, ValueError):
        agent_task_candidate.git(source, "worktree", "remove", "--force", folder)
    shutil.rmtree(folder, ignore_errors=True)
    if not keep_branch:
        with contextlib.suppress(OSError, ValueError):
            agent_task_candidate.git(source, "branch", "--quiet", "-D", branch)


def _holds(folder: str, commit: str, other: str) -> bool:
    """Whether the history of ``commit`` holds the commit ``other``."""
    try:
        agent_task_candidate.git(folder, "merge-base", "--is-ancestor", other, commit)
    except ValueError:
        return False
    return True


def _snapshot(rec: store.AgentTask, head: str, paths: list[str]) -> tuple[str, list[str]]:
    """A commit on ``head`` of the files ``paths`` as the worktree holds them (``head`` itself when none of them differs) and the paths git would
    not take. It is built in an index of its own, so a lock a killed run left, and what it had staged, are neither in the way nor touched."""
    folder, left = rec.workdir, []
    with tempfile.TemporaryDirectory(prefix="poolhouse-agent-index-") as held:
        index = {"GIT_INDEX_FILE": str(Path(held) / "index")}
        agent_task_candidate.git(folder, "read-tree", head, env=index)
        for path in paths:
            try:
                agent_task_candidate.stage(folder, path, Path(index["GIT_INDEX_FILE"]))
            except ValueError:
                if os.path.lexists(Path(folder) / path):   # a name that is neither there nor in the commit holds nothing to keep
                    left.append(path)
        tree = agent_task_candidate.git(folder, "write-tree", env=index).decode().strip()
    if tree == agent_task_candidate.git(folder, "rev-parse", f"{head}^{{tree}}").decode().strip():
        return head, left
    subject = " ".join(rec.task.split())[:60]
    message = f"agent {rec.name}: {subject}\n\nWork of a local coding agent for {rec.lead}, not yet reviewed by it."
    commit = agent_task_candidate.git(folder, "commit-tree", tree, "-p", head, "-m", message, env=identity(rec.name))
    return commit.decode().strip(), left


def _nested_worktrees(folder: str) -> list[str]:
    """Keep nested checkouts, including ignored ones, without running their Git configuration."""
    found = set()
    for row in agent_task_candidate.git(folder, "ls-files", "-s", "-z").split(b"\0"):
        fields, _, name = row.partition(b"\t")
        if not fields.startswith(b"160000 "):
            continue
        path = Path(folder) / os.fsdecode(name)
        if not os.path.lexists(path):
            continue
        if path.is_symlink():
            found.add(os.fsdecode(name))
            continue
        try:
            if path.is_dir() and not any(path.iterdir()):
                continue
        except OSError:
            pass  # The checkout could hold work we cannot inspect.
        found.add(os.fsdecode(name))

    root = Path(folder)

    def unreadable(_error: OSError) -> None:
        found.add(".")  # A folder we could not inspect may contain work.

    for current, dirs, names in os.walk(root, topdown=True, onerror=unreadable, followlinks=False):
        here = Path(current)
        bare = {"HEAD", "objects", "refs"} <= (set(dirs) | set(names))
        if here != root and (os.path.lexists(here / ".git") or bare):
            found.add(str(here.relative_to(root)))
            dirs.clear()
        else:
            dirs[:] = [name for name in dirs if name != ".git"]
    return sorted(found)


def _kept(rec: store.AgentTask) -> tuple[str, str, list[str]]:
    """Put what the worktree of ``rec`` holds on its branch: ``(branch, commit, paths left in the worktree)``, the branch and commit empty when
    nothing was changed. Where the agent's own commits leave its branch and its checkout apart, the checkout's go to a second branch, so neither
    is lost. OSError or ValueError when git cannot."""
    head = _head(rec.workdir)
    if not head:
        raise ValueError("the worktree has no commit checked out")
    rows = _rows(rec.workdir)
    paths = [each for each in rows if not secretpaths.name_hit(each) and not each.endswith("/")]
    commit, left = _snapshot(rec, head, paths)
    left += [each for each in rows if each not in paths]
    left = sorted(set(left) | set(_nested_worktrees(rec.workdir)))
    branch, tip = rec.branch, _head(rec.workdir, f"refs/heads/{rec.branch}")
    if tip and _holds(rec.workdir, tip, commit):
        commit = tip
    elif tip and not _holds(rec.workdir, commit, tip):
        branch = f"{rec.branch}-head"
    if commit == rec.commit and tip in ("", rec.commit):
        return "", "", left
    agent_task_candidate.git(rec.workdir, "update-ref", f"refs/heads/{branch}", commit)
    return branch, commit, left


def _on(rec: store.AgentTask, branch: str, left: list[str]) -> str:
    """Where what the run changed is, past the branch ``branch``: a second branch's other half, and what stayed in the worktree."""
    other = f", and branch {rec.branch} holds the commits it made there" if branch != rec.branch else ""
    stayed = (f"; {len(left)} file(s) that cannot go into a commit (a credential name, a nested repository) stay in its worktree {rec.workdir}"
              if left else "")
    return f"{other}{stayed}"


def settled(rec: store.AgentTask, state: str) -> tuple[str, str, dict[str, str]]:
    """What becomes of the worktree of a run that ended in ``state``: ``(state, what the lead is told, the branch and commit kept)``. Its changes
    are committed to its branch whatever the state, and the worktree is removed once nothing is left in it. One that cannot be committed is left as
    it is, and a run `done` or `partial` then ends `unapplied`. The end of a run starts the project's worktree tidy (`poolhouse.tidy`)."""
    found = _settled(rec, state)
    tidy.start(rec.source)
    return found


def _settled(rec: store.AgentTask, state: str) -> tuple[str, str, dict[str, str]]:
    kept = {"branch": "", "commit": ""}
    if not Path(rec.workdir).is_dir():
        return state, "", kept
    try:
        branch, commit, left = _kept(rec)
    except (OSError, ValueError) as error:
        said = f"its changes could not be committed ({error}): they stay in its worktree {rec.workdir} on branch {rec.branch}"
        return "unapplied" if state in ("done", "partial") else state, said, {**kept, "branch": rec.branch}
    if not left:
        removed(rec.source, rec.workdir, rec.branch, keep_branch=bool(commit))
    if not commit:
        stayed = _on(rec, rec.branch, left)
        return state, f"nothing was committed{stayed}" if left else "it changed nothing, so its worktree and branch are removed", kept
    gone = "" if left else ", and the worktree is removed"
    if state in ("done", "partial"):
        said = (f"a review is waiting for you: branch {branch} at {commit}{_on(rec, branch, left)}. Review it, grade it (`poolhouse-agent grade "
                f"{rec.name} ...`) and land it yourself: nothing was merged or pushed{gone}")
    else:
        said = (f"the run ended {state}: what it changed is kept on branch {branch} at {commit}{_on(rec, branch, left)}, which nothing has "
                f"accepted; nothing was merged or pushed{gone}")
    return state, said, {"branch": branch, "commit": commit}


def recovered(rec: store.AgentTask) -> str:
    """For a run whose runner is gone with no result (killed, or the computer restarted): its changes committed to its branch, its worktree left as
    it is, since a program of the run may still use it. What the lead is told; empty for any other run and where nothing was changed."""
    here = agent_task_record.folder(rec.name)
    gone = (store.status(rec.name).get("state") in agent_task_record.LIVE and jobs.recorded(agent_task_record.JOB, home=here)
            and not jobs.alive(agent_task_record.JOB, home=here))
    if not rec.branch or not gone or store.result(rec.name) or not Path(rec.workdir).is_dir():
        return ""
    try:
        branch, commit, left = _kept(rec)
    except (OSError, ValueError) as error:
        return f"its changes could not be committed ({error}): they are in its worktree {rec.workdir}"
    if not commit:
        return ""
    return (f"its runner ended without a result: what it changed is kept on branch {branch} at {commit}{_on(rec, branch, left)}; its worktree "
            f"{rec.workdir} is left until `poolhouse-agent stop {rec.name}`")
