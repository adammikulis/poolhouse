"""What keeps the work of a run that ended: the push of its branch to origin, and the words that tell the next run of the job what the run before
did. The branch and its worktree are the run's (the run's branch module); nothing here knows a run, only a folder, branch names and what happened."""

from __future__ import annotations

import os
import subprocess

from poolhouse import branches
from poolhouse.workspace import nudge_fence

__all__ = ["MARK", "PUSH_S", "network", "note", "push"]

PUSH_S = 120
"""The seconds a push of a branch to origin may take before it is given up on and the branch stays on the machine, said so."""
MARK = "\n\nThis run continues the work of "
"""Where the words of a note begin in a brief: a run that continues a run that continued takes the brief before it, so the notes do not pile up."""
SHOWN = 3000
"""The characters of a diff stat or of a test run a note quotes; the rest is in the branch and the run's record."""


def network(folder: str, *words: str) -> tuple[int, str]:
    """``git`` ``words`` in ``folder`` as this account runs git (its credentials, its remotes), asked nothing and with no hook of the repository;
    its exit status and what it printed."""
    argv = ["git", "-c", f"core.hooksPath={os.devnull}", "-C", folder, *words]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=PUSH_S, check=False, stdin=subprocess.DEVNULL,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.SubprocessError) as why:
        return 1, str(why)
    return done.returncode, (done.stdout + done.stderr).strip()


def push(folder: str, names: list[str]) -> str:
    """Push the branches ``names`` of the repository at ``folder`` to origin, each under its own name and never forced: a branch that origin holds
    differently stays as it is there. What became of them, as a sentence; the local branch is the work's one copy until it says pushed."""
    code, remotes = network(folder, "remote")
    if code or branches.REMOTE not in remotes.split():
        return f"it is kept on the local branch only: this project has no remote {branches.REMOTE} to push it to"
    said = []
    for name in dict.fromkeys(names):
        code, why = network(folder, "push", "--quiet", branches.REMOTE, f"refs/heads/{name}:refs/heads/{name}")
        line = next((each.strip() for each in why.splitlines() if each.strip()), "no reason given")[:200]
        said.append(f"pushed to {branches.REMOTE} as {name}" if not code else
                    f"not pushed to {branches.REMOTE} ({line}); it is kept on the local branch {name} and the next end of a run pushes it again")
    return "; ".join(said)


def note(before: str, ended: str, where: tuple[str, str, str], told: tuple[str, str]) -> str:
    """The text the run after the run ``before`` is given after its brief: ``before`` ended ``ended`` (state and why), its work is committed on a
    branch at a commit, in this worktree, past a base (``where``: branch, commit, base), and ``told`` is what it changed (the stat against the base)
    and what its last test run said."""
    branch, tip, base = where
    parts = [f"{MARK.strip()} {before}, the run before you, which ended {ended}.",
             f"Its work is already here, committed on branch {branch}" + (f" at {tip[:12]}" if tip else "") + " in this worktree. Do not start over "
             f"and do not redo it: read what it changed (`git diff --stat {base[:12]}`, then the files), then finish the task from there."]
    for title, words in zip(("What it changed (files, lines)", "What its last test run said"), told, strict=True):
        parts.append(f"{title}:\n{nudge_fence.fenced([nudge_fence.clean(words[:SHOWN])])}" if words else f"{title}: nothing.")
    return "\n\n" + "\n\n".join(parts) + "\n"
