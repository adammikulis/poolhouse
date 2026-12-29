"""The worktree and branch of an agent that edits a git project, which the launcher makes beside it from the commit it is at, so that the lead's
checkout is never written.

However a run ends (done, rejected, failed, stopped, killed, or ended for want of progress), what it changed is committed there by name, on top of
whatever the agent had committed itself, and the branch is pushed to origin under its own name (`keeping.push`: never forced, never another
branch), so that no end of a run loses work: not a restart of the computer, nor a lost worktree. The branch is left for the session that started
the agent to review, grade and land, and its worktree is kept as long as the branch holds work (`trees.sweep` removes it once it has landed): the
next run of the same job continues on that branch and in that worktree (`continued`), not from the project's commit. What cannot be committed (a
credential name, a nested repository, a git that fails) stays in the worktree. A branch and worktree are removed only when nothing was changed.
Nothing is merged, no hook of the repository runs and no git configuration is written; a file git ignores is no part of the work.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from poolhouse import (
    agent_job_candidate,
    agent_job_record,
    branches,
    home,
    keeping,
    secretpaths,
    tidy,
)

__all__ = ["BRANCHES", "changed", "continuable", "continued", "identity", "made", "own", "recovered", "removed", "root_of", "settled", "stat",
           "uncommitted"]

BRANCHES = "agent/"
"""What the name of every branch made here starts with."""
IDENTITY = "poolhouse.invalid"


def identity(name: str) -> dict[str, str]:
    """The variables that make git name agent ``name`` as the author and committer, and never a person."""
    return {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
            for field, value in (("NAME", name), ("EMAIL", f"{name}@{IDENTITY}"))}


def _head(source: str, ref: str = "HEAD") -> str:
    try:
        return agent_job_candidate.git(source, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    except (OSError, ValueError):
        return ""


def root_of(source: str) -> str:
    """The folder an edit of ``source`` is made of: the top of the git checkout that holds it, else ``source`` itself, also for a folder that
    checkout ignores, and below a repository of the home folder or above it (somebody's dotfiles), which are no part of it."""
    here = Path(source)
    root = next((each for each in (here, *here.parents) if os.path.lexists(each / ".git")), here)
    if root != here:
        user = home.user_home().resolve()
        if root == user or root in user.parents:
            return source
        inside = here.relative_to(root).as_posix()
        with contextlib.suppress(OSError, ValueError):
            listed = agent_job_candidate.git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", "--", inside)
            if listed == os.fsencode(f"{inside}/\0"):
                return source
    return str(root)


def own(source: str, *, in_place: bool) -> bool:
    """Whether an edit of ``source`` (`root_of`) is made in a worktree of its own; False for the folder itself: no git checkout, one with no
    commit, or a linked worktree the lead named ``in_place``. A run never falls back into a checkout: ValueError where git cannot read it, and
    for ``in_place`` on a primary checkout, which other work and what is installed from it read."""
    if not os.path.lexists(Path(source) / ".git"):
        return False
    try:
        if not agent_job_candidate.git(source, "rev-list", "-n1", "--all").strip():
            return False
        places = agent_job_candidate.git(source, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    except (OSError, ValueError) as why:
        raise ValueError(f"git cannot read {source} ({why}), so the agent gets no worktree of its own, and it is never let into the "
                         "checkout itself instead") from why
    if not in_place:
        return True
    git_dir, common = places.splitlines()
    if git_dir == common:
        raise ValueError(f"{source} is a primary checkout, which no agent job edits in place: leave --in-place out and it gets a worktree "
                         "of its own")
    return False


def _rows(folder: str) -> list[str]:
    """Every file of the checkout ``folder`` that differs from its commit, new ones included; a nested repository is one name ending in ``/``."""
    rows = agent_job_candidate.git(folder, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").split(b"\0")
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
    agent_job_candidate.git(source, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(folder), "HEAD")
    return str(folder), branch


Rec = agent_job_record.AgentJob
"""A run's record, as the functions that keep and continue its work take it."""
_git = agent_job_candidate.git


def _running(rec: Rec) -> bool:
    return agent_job_record.state_of(rec.name)[0] in agent_job_record.LIVE


def continuable(prior: Rec) -> bool:
    """Whether the run ``prior`` left work a later run of its job continues: it had a branch of its own, which holds a commit past the one it
    started from, here or on origin, and its run has ended."""
    if not prior.branch or not prior.edit or _running(prior):
        return False
    tip = _head(prior.source, f"refs/heads/{prior.branch}")
    return tip != prior.commit if tip else keeping.holds(prior.source, prior.branch, origin_of(prior))


def stat(prior: Rec) -> str:
    """What ``prior`` changed, as git counts it: its branch against the commit it started from; empty where git cannot say."""
    for ref in (f"refs/heads/{prior.branch}", f"refs/remotes/{branches.REMOTE}/{prior.branch}"):
        try:
            return _git(prior.source, "diff", "--stat", f"{prior.commit}..{ref}").decode("utf-8", "replace").strip()
        except ValueError:
            continue
    return ""


def continued(prior: Rec) -> tuple[str, str]:
    """The worktree and branch the run after ``prior`` continues in: ``(folder, branch)``, those of ``prior`` itself, with whatever its worktree
    held uncommitted put on the branch first. A worktree that is gone (a tidy, a restored machine) is made again from the branch, which is
    fetched from origin where this machine has lost it. ValueError for a run still live, a worktree on another branch or a branch nowhere."""
    if _running(prior):
        raise ValueError(f"{prior.name} is still running: `stop {prior.name}` ends it, and a run then continues its work")
    folder, branch = prior.workdir, prior.branch
    if not branch or not prior.edit:
        raise ValueError(f"{prior.name} has no branch of its own to continue")
    if not Path(folder).is_dir():
        if not _head(prior.source, f"refs/heads/{branch}"):
            came, why = keeping.fetch(prior.source, branch, origin_of(prior))
            if not came:
                raise ValueError(f"branch {branch} is neither here nor on {branches.REMOTE}: {why}")
        with contextlib.suppress(ValueError):
            _git(prior.source, "worktree", "prune")
        _git(prior.source, "worktree", "add", "--quiet", folder, branch)
        return folder, branch
    on = _git(folder, "symbolic-ref", "-q", "HEAD").decode().strip() if _head(folder) else ""
    if on != f"refs/heads/{branch}":
        raise ValueError(f"the worktree {folder} is on {on or 'no branch'}, not on {branch}: it is not continued over what is there")
    kept, commit, _left = _kept(prior)
    if commit and kept != branch:   # its own commits and its files went to two branches: the files' is the one that goes on
        _git(folder, "symbolic-ref", "HEAD", f"refs/heads/{kept}")
        branch = kept
    _git(folder, "reset", "--quiet")   # the index follows the commit the files were put in
    return folder, branch


UNPUSHED = "unpushed"
"""The file in a run's folder that names the branches origin does not hold yet: the next look pushes them again, though the run never continues."""
ORIGIN = "origin"
"""The file in a run's folder that holds where origin was when the run started, read before the run could write the project's configuration: it is
the only address a push, a fetch or a look at origin is ever made to."""
AGAIN_S = 60.0
"""The seconds before a push that failed is tried again by a look."""
FILE_BYTES = 50 << 20
"""The largest file a run's commit takes: GitHub refuses one over 100 MB, which would refuse the whole push; a larger one stays in the worktree."""
RUN_BYTES = 256 << 20
"""The most one run's commit takes in all; what is past it stays in the worktree, said so."""
_BUSY = threading.Lock()
"""Held while a thread pushes again the branches of earlier runs (`repush_all`): one at a time, and never in a look of the job runner."""


def record_origin(rec: Rec, prior: Rec | None = None) -> None:
    """Keep where origin is for the run ``rec``: where its project says now, or, for a run that continues ``prior``, where the earlier run
    recorded it (what the project's configuration says by now may be a run's doing). Nothing is kept for a project with no plain origin."""
    address = origin_of(prior) if prior is not None else ""
    (agent_job_record.folder(rec.name) / ORIGIN).write_text(address or keeping.origin_of(rec.source), encoding="utf-8")


def origin_of(rec: Rec) -> str:
    """Where origin was when ``rec`` started; empty for a run that recorded none."""
    try:
        return (agent_job_record.folder(rec.name) / ORIGIN).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _pushed(rec: Rec, branch: str, commit_branch: str) -> str:
    """Push what a run kept (``branch``, and the branch its own commits are on when that is another) to the origin recorded for it and say what
    became of it. A push that did not go through is remembered in the run's folder (`UNPUSHED`), for `repush`."""
    names = [branch, commit_branch]
    every, said = keeping.push(rec.source if Path(rec.source).is_dir() else rec.workdir, names, origin_of(rec))
    mark = agent_job_record.folder(rec.name) / UNPUSHED
    if every:
        mark.unlink(missing_ok=True)
    else:
        mark.write_text(json.dumps(sorted(set(names))), encoding="utf-8")
    return said


def repush(rec: Rec, *, now: float | None = None, seconds: float | None = None) -> str:
    """Push again what an earlier end of the run ``rec`` could not push (it ended with no network, or origin refused): one try a `AGAIN_S`, at any
    look, so a run that is never continued still gets its branch to origin. A branch that is gone (landed, and tidied away) is no longer waited
    for. What became of it, as a sentence; empty when nothing waited."""
    mark = agent_job_record.folder(rec.name) / UNPUSHED
    if not mark.is_file() or (time.time() if now is None else now) - mark.stat().st_mtime < AGAIN_S:
        return ""
    try:
        names = [str(each) for each in json.loads(mark.read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        names = [rec.branch]
    folder = rec.source if Path(rec.source).is_dir() else rec.workdir
    names = [each for each in names if _head(folder, f"refs/heads/{each}")]
    if not names:
        mark.unlink(missing_ok=True)
        return ""
    every, said = keeping.push(folder, names, origin_of(rec), seconds=seconds)
    if every:
        mark.unlink(missing_ok=True)
    else:
        mark.touch()
    return said


def repush_all(say: Callable[[str], None]) -> None:
    """Start a thread of its own that pushes again, one run after another, every run that waits for a push, and says what became of each: a hanging
    origin holds that thread (for `keeping.PUSH_S` a push) and never a look of the job runner. One thread at a time."""
    waiting = [name for name in agent_job_record.names() if (agent_job_record.folder(name) / UNPUSHED).is_file()]
    if not waiting or not _BUSY.acquire(blocking=False):
        return

    def work() -> None:
        try:
            for name in waiting:
                if (rec := agent_job_record.load(name)) and (said := repush(rec)):
                    say(f"{name}: {said}")
        finally:
            _BUSY.release()

    threading.Thread(target=work, name="repush", daemon=True).start()


def removed(source: str, folder: str, branch: str, *, keep_branch: bool) -> None:
    """Remove the worktree ``folder`` and, unless ``keep_branch``, the branch; what is gone already stays gone."""
    with contextlib.suppress(OSError, ValueError):
        agent_job_candidate.git(source, "worktree", "remove", "--force", folder)
    shutil.rmtree(folder, ignore_errors=True)
    if not keep_branch:
        with contextlib.suppress(OSError, ValueError):
            agent_job_candidate.git(source, "branch", "--quiet", "-D", branch)


def _holds(folder: str, commit: str, other: str) -> bool:
    """Whether the history of ``commit`` holds the commit ``other``."""
    try:
        agent_job_candidate.git(folder, "merge-base", "--is-ancestor", other, commit)
    except ValueError:
        return False
    return True


def _snapshot(rec: agent_job_record.AgentJob, head: str, paths: list[str]) -> tuple[str, list[str]]:
    """A commit on ``head`` of the files ``paths`` as the worktree holds them (``head`` itself when none of them differs) and the paths git would
    not take. It is built in an index of its own, so a lock a killed run left, and what it had staged, are neither in the way nor touched."""
    folder, left = rec.workdir, []
    with tempfile.TemporaryDirectory(prefix="poolhouse-job-index-") as held:
        index = {"GIT_INDEX_FILE": str(Path(held) / "index")}
        agent_job_candidate.git(folder, "read-tree", head, env=index)
        for path in paths:
            try:
                agent_job_candidate.stage(folder, path, Path(index["GIT_INDEX_FILE"]))
            except ValueError:
                if os.path.lexists(Path(folder) / path):   # a name that is neither there nor in the commit holds nothing to keep
                    left.append(path)
        tree = agent_job_candidate.git(folder, "write-tree", env=index).decode().strip()
    if tree == agent_job_candidate.git(folder, "rev-parse", f"{head}^{{tree}}").decode().strip():
        return head, left
    subject = " ".join(rec.task.split())[:60]
    message = f"agent {rec.name}: {subject}\n\nWork of a local coding agent for {rec.lead}, not yet reviewed by it."
    commit = agent_job_candidate.git(folder, "commit-tree", tree, "-p", head, "-m", message, env=identity(rec.name))
    return commit.decode().strip(), left


def _nested_worktrees(folder: str) -> list[str]:
    """Keep nested checkouts, including ignored ones, without running their Git configuration."""
    found = set()
    for row in agent_job_candidate.git(folder, "ls-files", "-s", "-z").split(b"\0"):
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


def _bounded(folder: str, paths: list[str]) -> tuple[list[str], list[str]]:
    """``paths`` that a commit takes and those it leaves in the worktree for their size: a file over `FILE_BYTES`, and what comes after the first
    paths that together pass `RUN_BYTES`."""
    taken, left, total = [], [], 0
    for each in paths:
        try:
            size = os.lstat(Path(folder) / each).st_size
        except OSError:
            taken.append(each)   # a name that is no longer there is a deletion, which weighs nothing
            continue
        if size > FILE_BYTES or total + size > RUN_BYTES:
            left.append(each)
            continue
        total += size
        taken.append(each)
    return taken, left


def _kept(rec: agent_job_record.AgentJob) -> tuple[str, str, list[str]]:
    """Put what the worktree of ``rec`` holds on its branch: ``(branch, commit, paths left in the worktree)``, the branch and commit empty when
    nothing was changed. Where the agent's own commits leave its branch and its checkout apart, the checkout's go to a second branch, so neither
    is lost. OSError or ValueError when git cannot."""
    head = _head(rec.workdir)
    if not head:
        raise ValueError("the worktree has no commit checked out")
    rows = _rows(rec.workdir)
    paths = [each for each in rows if not secretpaths.name_hit(each) and not each.endswith("/")]
    paths, big = _bounded(rec.workdir, paths)
    commit, left = _snapshot(rec, head, paths)
    left += big
    left += [each for each in rows if each not in paths]
    left = sorted(set(left) | set(_nested_worktrees(rec.workdir)))
    branch, tip = rec.branch, _head(rec.workdir, f"refs/heads/{rec.branch}")
    if tip and _holds(rec.workdir, tip, commit):
        commit = tip
    elif tip and not _holds(rec.workdir, commit, tip):
        branch = f"{rec.branch}-head"
    if commit == rec.commit and tip in ("", rec.commit):
        return "", "", left
    agent_job_candidate.git(rec.workdir, "update-ref", f"refs/heads/{branch}", commit)
    return branch, commit, left


def _aligned(rec: Rec, branch: str) -> None:
    """Make the index of the worktree of ``rec`` the commit its checked-out branch ``branch`` was just moved to, so a kept worktree is clean (the
    files in it are the ones the commit holds) and a sweep of landed trees finds it so; its files are never touched."""
    if not Path(rec.workdir).is_dir():
        return
    with contextlib.suppress(OSError, ValueError):
        if _git(rec.workdir, "symbolic-ref", "-q", "HEAD").decode().strip() == f"refs/heads/{branch}":
            _git(rec.workdir, "reset", "--quiet")


def _on(rec: agent_job_record.AgentJob, branch: str, left: list[str]) -> str:
    """Where what the run changed is, past the branch ``branch``: a second branch's other half, and what stayed in the worktree."""
    other = f", and branch {rec.branch} holds the commits it made there" if branch != rec.branch else ""
    stayed = (f"; {len(left)} file(s) that cannot go into a commit (a credential name, a nested repository, a file or a run's total past the size one push takes: `FILE_BYTES`, `RUN_BYTES`) stay in its worktree {rec.workdir}"
              if left else "")
    return f"{other}{stayed}"


def settled(rec: agent_job_record.AgentJob, state: str) -> tuple[str, str, dict[str, str]]:
    """What becomes of the worktree of a run that ended in ``state``: ``(state, what the lead is told, the branch and commit kept)``. Its changes
    are committed to its branch whatever the state and the branch is pushed to origin (`keeping.push`); the worktree stays while the branch holds work, for
    the next run of the job to continue in (`continued`), and is removed with the branch only for a run that changed nothing. One that cannot be
    committed is left as it is, and a run `done` or `partial` then ends `unapplied`. The end of a run starts the project's worktree tidy
    (`poolhouse.tidy`). A run another run continues has handed its worktree on: nothing is committed or removed for it."""
    if later := agent_job_record.continuations(rec.name):
        return state, f"{later[-1]} goes on in its worktree {rec.workdir}: nothing of it is committed for {rec.name}", {"branch": rec.branch, "commit": ""}
    found = _settled(rec, state)
    tidy.start(rec.source)
    return found


def _settled(rec: agent_job_record.AgentJob, state: str) -> tuple[str, str, dict[str, str]]:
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
    sent = _pushed(rec, branch, rec.branch)
    if state in ("done", "partial"):
        said = (f"a review is waiting for you: branch {branch} at {commit}{_on(rec, branch, left)}. Review it, grade it (`poolhouse job grade "
                f"{rec.name} ...`) and land it yourself: nothing was merged; {sent}; its worktree {rec.workdir} is kept until it lands")
    else:
        said = (f"the run ended {state}: what it changed is kept on branch {branch} at {commit}{_on(rec, branch, left)}, which nothing has "
                f"accepted; nothing was merged; {sent}; its worktree {rec.workdir} is kept, and the next run of the job continues on that "
                f"branch (`start --continue {rec.name}`)")
    return state, said, {"branch": branch, "commit": commit}


def recovered(rec: agent_job_record.AgentJob) -> str:
    """For a run whose runner is gone with no result (killed, or the computer restarted): its changes committed to its branch, its worktree left as
    it is, since a program of the run may still use it. What the lead is told; empty for any other run, one another run continues, and where
    nothing was changed."""
    gone = (agent_job_record.job(rec.name) is not None and not agent_job_record.alive(rec.name)
            and agent_job_record.state_of(rec.name)[0] in ("failed", "stopped"))
    if not rec.branch or not gone or agent_job_record.result(rec.name) or not Path(rec.workdir).is_dir() or agent_job_record.continuations(rec.name):
        return ""
    try:
        branch, commit, left = _kept(rec)
    except (OSError, ValueError) as error:
        return f"its changes could not be committed ({error}): they are in its worktree {rec.workdir}"
    if not commit:
        return ""
    sent = _pushed(rec, branch, rec.branch)
    return (f"its runner ended without a result: what it changed is kept on branch {branch} at {commit}{_on(rec, branch, left)}; {sent}; its "
            f"worktree {rec.workdir} is kept, and the next run of the job continues on that branch")
