"""A coding harness's own folders and records, read and never written: whose task output a file is, and which sessions still run.

Claude Code keeps a session's task output and scratchpad under ``<temporary>/claude-<uid>/<project>/<session>/``, also makes scratchpads under
``<temporary>/claude-<uid>/s/<digits>/``, and records each running session as ``<its config folder>/sessions/<pid>.json``. No other harness's
layout is known here, so none of its files is taken for a session's.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from pathlib import Path

import psutil

from poolhouse import accountroots, home

__all__ = ["config_folder", "live_sessions", "session_in", "task_output"]

SESSION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SHORT = "s"
"""The folder whose scratchpads are named by digits that say nothing of which session made them (seen with Claude Code 2.1.353)."""
TASKS = "tasks"
KEPT = (TASKS, "scratchpad")


def config_folder() -> Path:
    """The harness's own settings folder, as this process's environment names it."""
    return home.expand(os.environ.get("CLAUDE_CONFIG_DIR") or home.user_home() / ".claude")


def _account_folder() -> Path:
    """The harness's folder of the account itself, whatever ``HOME`` the looking process was given; a test run keeps its own."""
    return (home.user_home() if accountroots.under_test() else accountroots.account_roots()[0].parent) / ".claude"


def _kept_in(path: str) -> tuple[str, ...]:
    """The folders ``path`` lies under in this account's temporary folder of the harness, when they are a session's; else none."""
    if not hasattr(os, "getuid"):
        return ()
    top = Path(os.path.realpath(os.environ.get("CLAUDE_CODE_TMPDIR") or "/tmp")) / f"claude-{os.getuid()}"   # noqa: S108 -- where the harness puts it
    where = Path(os.path.realpath(path))
    parts = where.relative_to(top).parts if where.is_relative_to(top) else ()
    if len(parts) <= 2 or parts[2] not in KEPT:
        return ()
    return parts if SESSION.fullmatch(parts[1]) or (parts[0] == SHORT and parts[1].isdigit()) else ()


def session_in(path: str) -> str:
    """The session whose task or scratchpad folder holds ``path``, else empty. Under `SHORT` the session cannot be told: the name returned
    there is not a session's (`SESSION`), so it is never taken to have ended."""
    parts = _kept_in(path)
    if not parts:
        return ""
    return parts[1] if SESSION.fullmatch(parts[1]) else f"{SHORT}/{parts[1]}"


def task_output(path: str) -> bool:
    """Whether ``path`` is in a session's ``tasks`` folder, where the harness itself captures what a command says. A scratchpad file is one
    somebody chose to write to."""
    parts = _kept_in(path)
    return bool(parts) and parts[2] == TASKS


def live_sessions(others: Iterable[Path] = ()) -> dict[str, int] | None:
    """The sessions whose process runs, each with that process's pid, by the records of the harness's folder as configured, of the account,
    of this ``HOME``, and of ``others`` (folders running processes name); None when that cannot be told: neither of the first two keeps
    records, or a record is unreadable."""
    own = {config_folder(), _account_folder()}   # a run with its own folder or HOME does not make the sessions of the account's ended
    if not any((folder / "sessions").is_dir() for folder in own):
        return None
    live = {}
    try:
        for each in (record for folder in {*own, home.user_home() / ".claude", *others}
                     for record in (folder / "sessions").glob("*.json") if record.is_file()):
            found = json.loads(each.read_text(encoding="utf-8"))
            if psutil.pid_exists(int(found["pid"])):
                live[str(found["sessionId"])] = int(found["pid"])
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        return None
    return live
