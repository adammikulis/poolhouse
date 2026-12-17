"""Ends the jobs of kind test a stopped subagent left running or queued."""

from __future__ import annotations

import sys
from pathlib import Path

import workspace_hook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def linked_worktree(root: Path) -> bool:
    """Whether ``root`` is a linked worktree (its .git is a file), not a primary checkout."""
    return (root / ".git").is_file()


def mine(spec: object, name: str, worktree: Path | None) -> bool:
    """Whether a job belongs to the subagent: it owns it, or the job runs in the subagent's own linked worktree."""
    if not isinstance(spec, dict):
        return False
    owner = spec.get("owner")
    if name and isinstance(owner, dict) and owner.get("id") == name:
        return True
    return worktree is not None and linked_worktree(worktree) and spec.get("root") == str(worktree)


def jobs_of(root: Path):
    """The jobs of kind test of the project that ``root`` belongs to."""
    import testkind

    from poolhouse.workspace import testruns
    return testkind.Jobs(testruns.scope(root))


def cancel(stage: str, cwd: str, name: str, environment: dict) -> list[str]:
    """Cancel every queued or running job of kind test of the subagent ``name`` that stopped in ``cwd``; returns the ids stopped.

    A job that cannot be stopped is reported as a warning and as an `announce blocked`.
    """
    if not cwd or not Path(cwd).is_dir():
        return []
    top = workspace_hook.attempt(["git", "-C", cwd, "rev-parse", "--show-toplevel"], stage)
    root = Path(top.stdout.strip()).resolve() if top is not None and top.returncode == 0 and top.stdout.strip() else None
    if root is None:
        return []
    stopped, failed = [], []
    try:
        import testkind
        jobs = jobs_of(root)
        for job in jobs.ids():
            if jobs.read(job).get("state") not in ("queued", "running"):
                continue
            spec = jobs.spec(job)
            if not mine(spec, name, root):
                continue
            try:
                jobs.cancel(job, name)
                stopped.append(job)
            except (OSError, ValueError, KeyError, testkind.Refused) as error:
                failed.append(f"{job}: {type(error).__name__}: {error}")
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        failed.append(f"jobs of kind test unreadable: {type(error).__name__}: {error}")
    for reason in failed:
        workspace_hook.warning(stage, f"could not stop a job of kind test of {name}: {reason}")
    if failed:
        workspace_hook.run(["poolhouse-workspace", "announce", "blocked",
                            f"{name} stopped with jobs of kind test left: {failed[0]}"[:200]], stage, environment=environment)
    return stopped
