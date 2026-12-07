"""What the next run of a job is told of the run before it, when it goes on from that run's branch and worktree (`agent_task_tree.continued`)
instead of starting from the project's commit: how the run before ended and why, what it changed (the stat of its branch against the commit it
started from) and what its last test run said. The words are the run's own and a local model's, so each is fenced as data.
"""

from __future__ import annotations

from poolhouse import (
    agent_task_candidate,
    agent_task_record,
    agent_task_review,
    agent_task_store as store,
    branches,
)
from poolhouse.workspace import nudge_fence

__all__ = ["MARK", "note"]

MARK = "\n\nThis task continues the work of "
"""Where the words of a note begin in a task: a run that continues a run that continued takes the task before it, so the notes do not pile up."""

SHOWN = 3000
"""The characters of a diff stat or of a test run the note quotes; the rest is in the branch and the run's record."""


def _stat(prior: store.AgentTask) -> str:
    """The files the run before changed, as git counts them: its branch against the commit it started from; what git cannot say is said so."""
    for ref in (f"refs/heads/{prior.branch}", f"refs/remotes/{branches.REMOTE}/{prior.branch}"):
        try:
            return agent_task_candidate.git(prior.source, "diff", "--stat", f"{prior.commit}..{ref}").decode("utf-8", "replace").strip()[:SHOWN]
        except ValueError:
            continue
    return ""


def _tests(prior: store.AgentTask) -> str:
    """The last test runs of the run before, how each ended and the end of what it printed; empty when it ran none."""
    try:
        return agent_task_review.tested(prior.name, "")[-SHOWN:]
    except (OSError, ValueError):
        return ""


def note(prior: store.AgentTask) -> str:
    """The text a run that continues ``prior``'s work is given after its task: it is in the same worktree on the same branch, what the run before
    did and why it ended."""
    state, detail = agent_task_record.state_of(prior.name)
    row = store.result(prior.name)
    why = str(row.get("error") or detail or "")
    tip = (row.get("tree") or {}).get("commit") or ""
    parts = [f"{MARK.strip()} {prior.name}, the run before you, which ended {state}" + (f" ({why[:400]})" if why else "") + ".",
             f"Its work is already here, committed on branch {prior.branch}" + (f" at {tip[:12]}" if tip else "") + f" in this worktree. Do not start over and do not "
             f"redo it: read what it changed (`git diff --stat {prior.commit[:12]}`, then the files), then finish the task from there."]
    for title, words in (("What it changed (files, lines)", _stat(prior)), ("What its last test run said", _tests(prior))):
        parts.append(f"{title}:\n{nudge_fence.fenced([nudge_fence.clean(words)])}" if words else f"{title}: nothing.")
    return "\n\n" + "\n\n".join(parts) + "\n"
