"""What the harness's events do to worktrees: a subagent's stop finishes its tree, its start takes that back, and a stop or a
merge starts the tidy in the background (`poolhouse.tidy`).

Imported by hooks that run on every tool call, so the library and the other hook modules are loaded only by the events that
need them.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

MERGE = re.compile(r"\bgh\s+pr\s+merge\b")


def _own_tree(event: dict) -> tuple[str, Path] | None:
    """(repository, tree) when the event names a subagent and the worktree the harness made for it (``agent-ID``) exists."""
    import workspace_hook  # noqa: F401 - puts this checkout's library on the path

    from poolhouse import trees

    agent, cwd = str(event.get("agent_id") or ""), str(event.get("cwd") or "")
    if not agent or not cwd or not Path(cwd).is_dir():
        return None
    try:
        found = trees.listing(cwd)
    except (RuntimeError, OSError):
        return None
    return next(((cwd, tree.path) for tree in found[1:] if tree.path.name == f"agent-{agent}"), None)


def stopped(event: dict) -> None:
    """A subagent stopped: its own tree is finished (removed once development holds it), and the tidy starts."""
    import subagent_records
    import workspace_hook

    from poolhouse import tidy, trees

    own = _own_tree(event)
    if own:
        try:
            trees.finish(own[0], own[1], str(subagent_records.load(str(event["agent_id"])).get("name") or ""))
        except (RuntimeError, OSError) as error:
            workspace_hook.warning("SubagentStop", f"the worktree was not marked finished: {error}")
    cwd = str(event.get("cwd") or "")
    if cwd and Path(cwd).is_dir():
        tidy.start(cwd, (os.getpid(), os.getppid()))


def resumed(event: dict) -> None:
    """A subagent started, perhaps again: the tree it works in is not finished."""
    import workspace_hook

    from poolhouse import trees

    own = _own_tree(event)
    if own:
        try:
            trees.resume(*own)
        except (RuntimeError, OSError) as error:
            workspace_hook.warning("SubagentStart", f"the worktree's finished mark stayed: {error}")


def merged(event: dict) -> None:
    """A shell command that merges a pull request ran: development holds more, so the tidy starts."""
    given = event.get("tool_input")
    command = given.get("command") if isinstance(given, dict) else None
    cwd = str(event.get("cwd") or "")
    if event.get("tool_name") != "Bash" or not isinstance(command, str) or not MERGE.search(command) or not Path(cwd).is_dir():
        return
    import workspace_hook  # noqa: F401 - puts this checkout's library on the path

    from poolhouse import tidy

    tidy.start(cwd, (os.getpid(), os.getppid()))
