"""A coding harness's own folders and records, read and never written: whose task output a file is, and which sessions still run.

Claude Code keeps a session's task output and scratchpad under ``<temporary>/claude-<uid>/<project>/<session>/`` and a record of each running
session as ``<its config folder>/sessions/<pid>.json``. No other harness's layout is known here, so none of its files is taken for a session's.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable
from pathlib import Path

import psutil

from poolhouse import home

__all__ = ["config_folder", "live_sessions", "session_in"]

SESSION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KEPT = ("tasks", "scratchpad")


def config_folder() -> Path:
    """The harness's own settings folder, as this process's environment names it."""
    return home.expand(os.environ.get("CLAUDE_CONFIG_DIR") or home.user_home() / ".claude")


def session_in(path: str) -> str:
    """The session whose task or scratchpad folder holds ``path``, in this account's temporary folder of the harness; else empty."""
    if not hasattr(os, "getuid"):
        return ""
    top = Path(os.path.realpath(os.environ.get("CLAUDE_CODE_TMPDIR") or "/tmp")) / f"claude-{os.getuid()}"   # noqa: S108 -- where the harness puts it
    where = Path(os.path.realpath(path))
    parts = where.relative_to(top).parts if where.is_relative_to(top) else ()
    return parts[1] if len(parts) > 2 and SESSION.fullmatch(parts[1]) and parts[2] in KEPT else ""


def live_sessions(others: Iterable[Path] = ()) -> set[str] | None:
    """The sessions whose process runs, by the records of the harness's folder as configured and as installed, and of ``others`` (folders
    running processes name); None when that cannot be told: neither of the first two keeps records, or a record is unreadable."""
    own = {config_folder(), home.user_home() / ".claude"}   # a run with its own folder does not make the sessions of the usual one ended
    if not any((folder / "sessions").is_dir() for folder in own):
        return None
    live = set()
    try:
        for each in (record for folder in {*own, *others} for record in (folder / "sessions").glob("*.json") if record.is_file()):
            found = json.loads(each.read_text(encoding="utf-8"))
            if psutil.pid_exists(int(found["pid"])):
                live.add(str(found["sessionId"]))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        return None
    return live
