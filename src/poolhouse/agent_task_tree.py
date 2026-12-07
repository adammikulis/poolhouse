"""The worktree and branch of an agent that edits a git project, which the launcher makes beside it from the commit it is at, so that the lead's
checkout is never written.

However a run ends (done, rejected, failed, stopped, killed, or ended for want of progress), what it changed is committed there by name, on top of
whatever the agent had committed itself, and the branch is pushed to origin under its own name (`pushed`: never forced, never another branch), so
that no end of a run loses work: not a restart of the computer, nor a lost worktree. The branch is left for the session that started the agent
to review, grade and land, and its worktree is kept as long as the branch holds work (`trees.sweep` removes it once it has landed): the next run
of the same job continues on that branch and in that worktree (`continued`), not from the project's commit. What cannot be committed (a
credential name, a nested repository, a git that fails) stays in the worktree. A branch and worktree are removed only when nothing was changed.
Nothing is merged, no hook of the repository runs and no git configuration is written; a file git ignores is no part of the work.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from poolhouse import (
    agent_task_candidate,
    agent_task_record,
    agent_task_store as store,
    branches,
    jobs,
    secretpaths,
    tidy,
)

__all__ = ["BRANCHES", "changed", "continuable", "continued", "identity", "made", "possible", "pushed", "recovered", "removed", "settled", "uncommitted"]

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


def _held_here(source: str, branch: str) -> bool:
    """Whether the branch ``branch`` of the project ``source`` exists on this machine."""
    return bool(_head(source, f"refs/heads/{branch}"))


def continuable(prior: store.AgentTask) -> bool:
    """Whether the run ``prior`` left work a later run of its job continues: it had a branch of its own, which holds a commit past the one it
    started from, here or on origin, and its run has ended."""
    if not prior.branch or not prior.edit or agent_task_record.state_of(prior.name)[0] in agent_task_record.LIVE:
        return False
    tip = _head(prior.source, f"refs/heads/{prior.branch}") or _head(prior.source, f"refs/remotes/{branches.REMOTE}/{prior.branch}")
    return bool(tip) and tip != prior.commit


def continued(prior: store.AgentTask) -> tuple[str, str]:
    """The worktree and branch the run after ``prior`` continues in: ``(folder, branch)``, those of ``prior`` itself, with whatever its worktree
    held uncommitted put on the branch first. A worktree that is gone (a tidy, a restored machine) is made again from the branch, which is
    fetched from origin where this machine has lost it. ValueError for a run still live, a worktree on another branch or a branch nowhere."""
    if agent_task_record.state_of(prior.name)[0] in agent_task_record.LIVE:
        raise ValueError(f"{prior.name} is still running: `poolhouse-agent stop {prior.name}` ends it, and a run then continues its work")
    folder, branch = prior.workdir, prior.branch
    if not branch or not prior.edit:
        raise ValueError(f"{prior.name} has no branch of its own to continue")
    if not Path(folder).is_dir():
        if not _held_here(prior.source, branch):
            code, why = _network(prior.source, "fetch", "--quiet", branches.REMOTE, f"refs/heads/{branch}:refs/heads/{branch}")
            if code:
                raise ValueError(f"branch {branch} is neither here nor on {branches.REMOTE}: {why[:200]}")
        with contextlib.suppress(ValueError):
            agent_task_candidate.git(prior.source, "worktree", "prune")
        agent_task_candidate.git(prior.source, "worktree", "add", "--quiet", folder, branch)
        return folder, branch
    on = agent_task_candidate.git(folder, "symbolic-ref", "-q", "HEAD").decode().strip() if _head(folder) else ""
    if on != f"refs/heads/{branch}":
        raise ValueError(f"the worktree {folder} is on {on or 'no branch'}, not on {branch}: it is not continued over what is there")
    kept, commit, _left = _kept(prior)
    if commit and kept != branch:   # its own commits and its files went to two branches: the files' is the one that goes on
        agent_task_candidate.git(folder, "symbolic-ref", "HEAD", f"refs/heads/{kept}")
        branch = kept
    agent_task_candidate.git(folder, "reset", "--quiet")   # the index follows the commit the files were put in
    return folder, branch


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


PUSH_S = 120
"""The seconds a push of a branch to origin may take before it is given up on and the branch stays on the machine, said so."""


def _network(folder: str, *words: str) -> tuple[int, str]:
    """``git`` ``words`` in ``folder`` as this account runs git (its credentials, its remotes), asked nothing and with no hook of the repository;
    its exit status and what it printed."""
    argv = ["git", "-c", f"core.hooksPath={os.devnull}", "-C", folder, *words]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=PUSH_S, check=False, stdin=subprocess.DEVNULL,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError) as why:
        return 1, str(why)
    return done.returncode, (done.stdout + done.stderr).strip()


def pushed(rec: store.AgentTask, names: list[str]) -> str:
    """Push the branches ``names`` of agent ``rec`` to origin, each under its own name and never forced: a branch that origin holds differently
    stays as it is there. What became of them, as a sentence; the local branch is the work's one copy until it says pushed."""
    folder = rec.workdir if Path(rec.workdir).is_dir() else rec.source
    code, remotes = _network(folder, "remote")
    if code or branches.REMOTE not in remotes.split():
        return f"it is kept on the local branch only: this project has no remote {branches.REMOTE} to push it to"
    said = []
    for name in dict.fromkeys(names):
        code, why = _network(folder, "push", "--quiet", branches.REMOTE, f"refs/heads/{name}:refs/heads/{name}")
        line = next((each.strip() for each in why.splitlines() if each.strip()), "no reason given")[:200]
        said.append(f"pushed to {branches.REMOTE} as {name}" if not code else
                    f"not pushed to {branches.REMOTE} ({line}); it is kept on the local branch {name} and the next end of a run pushes it again")
    return "; ".join(said)


def _aligned(rec: store.AgentTask, branch: str) -> None:
    """Make the index of the worktree of ``rec`` the commit its checked-out branch ``branch`` was just moved to, so a kept worktree is clean (the
    files in it are the ones the commit holds) and a sweep of landed trees finds it so; its files are never touched."""
    if not Path(rec.workdir).is_dir():
        return
    with contextlib.suppress(OSError, ValueError):
        if agent_task_candidate.git(rec.workdir, "symbolic-ref", "-q", "HEAD").decode().strip() == f"refs/heads/{branch}":
            agent_task_candidate.git(rec.workdir, "reset", "--quiet")


def _on(rec: store.AgentTask, branch: str, left: list[str]) -> str:
    """Where what the run changed is, past the branch ``branch``: a second branch's other half, and what stayed in the worktree."""
    other = f", and branch {rec.branch} holds the commits it made there" if branch != rec.branch else ""
    stayed = (f"; {len(left)} file(s) that cannot go into a commit (a credential name, a nested repository) stay in its worktree {rec.workdir}"
              if left else "")
    return f"{other}{stayed}"


def settled(rec: store.AgentTask, state: str) -> tuple[str, str, dict[str, str]]:
    """What becomes of the worktree of a run that ended in ``state``: ``(state, what the lead is told, the branch and commit kept)``. Its changes
    are committed to its branch whatever the state and the branch is pushed to origin (`pushed`); the worktree stays while the branch holds work, for
    the next run of the job to continue in (`continued`), and is removed with the branch only for a run that changed nothing. One that cannot be
    committed is left as it is, and a run `done` or `partial` then ends `unapplied`. The end of a run starts the project's worktree tidy
    (`poolhouse.tidy`)."""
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
    if not commit:
        if not left:
            removed(rec.source, rec.workdir, rec.branch, keep_branch=False)
        stayed = _on(rec, rec.branch, left)
        return state, f"nothing was committed{stayed}" if left else "it changed nothing, so its worktree and branch are removed", kept
    _aligned(rec, branch)
    sent = pushed(rec, [branch, rec.branch] if branch != rec.branch else [branch])
    if state in ("done", "partial"):
        said = (f"a review is waiting for you: branch {branch} at {commit}{_on(rec, branch, left)}. Review it, grade it (`poolhouse-agent grade "
                f"{rec.name} ...`) and land it yourself: nothing was merged; {sent}; its worktree {rec.workdir} is kept until it lands")
    else:
        said = (f"the run ended {state}: what it changed is kept on branch {branch} at {commit}{_on(rec, branch, left)}, which nothing has "
                f"accepted; nothing was merged; {sent}; its worktree {rec.workdir} is kept, and the next run of the job continues on that "
                f"branch (`poolhouse-agent start --continue {rec.name}`)")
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
    sent = pushed(rec, [branch, rec.branch] if branch != rec.branch else [branch])
    return (f"its runner ended without a result: what it changed is kept on branch {branch} at {commit}{_on(rec, branch, left)}; {sent}; its "
            f"worktree {rec.workdir} is kept, and the next run of the job continues on that branch")
