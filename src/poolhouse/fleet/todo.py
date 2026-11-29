"""The task list of one project folder: edited in the app (`todo-panel`), taken by agents in the order shown. It is kept in Poolhouse's state,
never in the project, and every folder and worktree of a repository reads the same list."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from poolhouse import files, home, lock

__all__ = ["MOST", "change", "items", "take"]

MOST = 2000
"""The characters of one task."""
ROWS = 500


def _main(folder: Path | str) -> Path:
    """The main working tree of the repository ``folder`` is in, else the folder itself."""
    here = Path(folder).expanduser().resolve()
    for each in (here, *here.parents):
        git = each / ".git"
        if git.is_dir():
            return each
        if git.is_file():
            common = (each / git.read_text(encoding="utf-8").partition(":")[2].strip()).resolve()
            return common.parent.parent.parent if common.parent.name == "worktrees" else each
    return here


def _path(folder: Path | str) -> Path:
    return home.state("todo", hashlib.sha256(str(_main(folder)).encode()).hexdigest()[:24] + ".json")


def items(folder: Path | str) -> list[dict[str, Any]]:
    """The tasks of the project at ``folder``, first to be taken first."""
    return list(files.read_json(_path(folder), {}).get("items", []))


def _text(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > MOST:
        raise ValueError(f"write a task of at most {MOST} characters")
    return text


def _at(rows: list[dict[str, Any]], ident: Any) -> int:
    for place, row in enumerate(rows):
        if row["id"] == ident:
            return place
    raise ValueError("no such task: it may have been finished or deleted")


def change(folder: Path | str, doc: dict[str, Any]) -> list[dict[str, Any]]:
    """One edit, ``{"action": "add"|"edit"|"delete"|"move"|"hold", ...}``; the list as it is after it."""
    path, action = _path(folder), doc.get("action")
    path.parent.mkdir(parents=True, exist_ok=True)
    with lock.held(path.with_suffix(".lock")):
        rows = items(folder)
        if action == "add":
            if len(rows) >= ROWS:
                raise ValueError(f"a list holds at most {ROWS} tasks")
            rows.append({"id": uuid.uuid4().hex[:8], "text": _text(doc.get("text")), "held": False, "taken": ""})
        elif action == "edit":
            rows[_at(rows, doc.get("id"))]["text"] = _text(doc.get("text"))
        elif action == "delete":
            del rows[_at(rows, doc.get("id"))]
        elif action == "move":
            to = doc.get("to")
            if not isinstance(to, int):
                raise ValueError("a task moves to a place in the list")
            rows.insert(max(to, 0), rows.pop(_at(rows, doc.get("id"))))
        elif action == "hold":
            row = rows[_at(rows, doc.get("id"))]
            row["held"] = bool(doc.get("held"))
            if not row["held"]:
                row["taken"] = ""   # resumed: any agent may take it again
        else:
            raise ValueError("a task is added, edited, deleted, moved or held")
        files.write_json(path, {"items": rows})
    return rows


def take(folder: Path | str, who: str) -> dict[str, Any] | None:
    """The first task that is neither held nor taken, now taken by ``who``; None when there is none."""
    path = _path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    with lock.held(path.with_suffix(".lock")):
        rows = items(folder)
        found = next((row for row in rows if not row["held"] and not row["taken"]), None)
        if found:
            found["taken"] = who
            files.write_json(path, {"items": rows})
    return found
