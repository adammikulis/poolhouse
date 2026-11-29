"""The writes a delegate's run was refused, decided from what the runner sees: what its hook answered each call and the harness's own tool
events, never the model's words.

What a call writes is read by the guard's own parser (`guard.unboxed.written`). Refused by Poolhouse's tool rules (`RULES`): a call that writes
which the hook denied, unless an editing tool later completed on the same path. A command or an edit that merely failed (a search with no match,
text an edit does not find) is none. What a program writes without the line saying so is not seen here.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import safetext
from poolhouse.guard import unboxed
from poolhouse.isolation.publication import NAME

__all__ = ["RULES", "Refused", "Writes", "said", "writes"]

RULES = "rules"
BY = {RULES: "Poolhouse's tool rules"}
EDITING = frozenset({"edit", "write"})
"""The tools, in lower case, that always change files."""
SHELL = frozenset({"bash", "shell"})
LISTED = 5
"""The refused paths a notice names before it only counts the rest."""


def _written(command: str, ground: unboxed.Ground, workdir: str = "") -> list[str]:
    """What the guard reads the shell line ``command`` to write; empty for a line it cannot take."""
    try:
        return unboxed.written("Bash", {"command": command, "workdir": workdir}, ground)
    except (OSError, ValueError, RecursionError):
        return []


def writes(command: str) -> bool:
    """Whether a shell line asks to change files, as the guard reads its text, never running it. What a program or a script changes without the
    line saying so is not seen here."""
    return bool(_written(command, unboxed.Ground("/", "/", "")))


@dataclass(frozen=True, slots=True)
class Refused:
    """One write a run was refused: the path (from the folder the run works in, when inside it), the tool and who refused (`RULES`)."""

    path: str
    tool: str
    by: str


def _named(arguments: Mapping[str, Any]) -> str:
    return next((str(arguments[key]) for key in ("file_path", "path", "filePath") if isinstance(arguments.get(key), str)), "")


class Writes:
    """The writes of one run, as the hook's calls (`asked`) and the harness's tool events (`ran`) report them. ``folder`` is the folder the run
    works in and ``home`` the home its shell has."""

    def __init__(self, folder: str, home: str = "") -> None:
        self.folder, self.home = folder, home
        self._refused: dict[str, Refused] = {}
        self._calls: dict[str, tuple[str, str, list[str]]] = {}
        """Of each call the hook was asked about: the tool, the shell line as the model gave it (the plugin rewrites one after) and what it
        writes."""
        self._through: set[str] = set()
        """The writing calls the hook let through that have not failed."""
        self._denied: set[str] = set()
        self._done = False
        self._lock = threading.Lock()

    @property
    def wrote(self) -> bool:
        """Whether any writing call went through."""
        with self._lock:
            return self._done or bool(self._through)

    def _shown(self, path: str) -> str:
        full = os.path.normpath(str(Path(self.folder) / path))
        for here in (os.path.normpath(self.folder), os.path.realpath(self.folder)):
            if full == here:
                return "."
            if full.startswith(here + os.sep):
                return Path(full).relative_to(here).as_posix()
        return full

    def _paths(self, tool: str, arguments: Mapping[str, Any], command: str) -> list[str]:
        """What a call of ``tool`` writes; empty for a call that writes nothing."""
        if tool in EDITING:
            return [_named(arguments)] if _named(arguments) else []
        if tool not in SHELL:
            return []
        return _written(command, unboxed.Ground(self.folder, self.home, ""), str(arguments.get("workdir") or ""))

    def asked(self, call: str, name: str, arguments: Mapping[str, Any], denied: bool) -> None:
        """Take in one call the hook answered."""
        held = safetext.utf8(dict(arguments))
        tool, command = name.lower(), str(held.get("command") or "")
        paths = list(dict.fromkeys(self._shown(each) for each in self._paths(tool, held, command)))
        with self._lock:
            self._calls[call] = (tool, command, paths)
            if denied:
                self._denied.add(call)
                self._refused.update((path, Refused(path, tool, RULES)) for path in paths)
            elif paths:
                self._through.add(call)

    def ran(self, part: Mapping[str, Any]) -> None:
        """Take in one ``tool_use`` event of the harness: the part of a call that has ended, completed or in an error."""
        state = safetext.utf8(part.get("state")) if isinstance(part.get("state"), dict) else {}
        arguments = state.get("input") if isinstance(state.get("input"), dict) else {}
        call = str(part.get("id") or part.get("callID") or "")
        with self._lock:
            if call in self._denied:
                return
            tool, command, paths = self._calls.get(call) or (str(part.get("tool") or "").lower(), str(arguments.get("command") or ""), [])
            if state.get("status") == "error":
                self._through.discard(call)
            elif state.get("status") == "completed" and tool in EDITING:
                # only an edit that completed shows the path was written after all: how a shell line did is not told
                self._done = True
                for path in paths or [self._shown(each) for each in self._paths(tool, arguments, command)]:
                    self._refused.pop(path, None)

    def refused(self) -> tuple[Refused, ...]:
        """The writes refused."""
        with self._lock:
            return tuple(self._refused.values())


def _token(path: str) -> str:
    """``path`` as a notice names it: quoted when it is a plain short name, else a digest, so that no text the model chose reads as a sentence."""
    if NAME.fullmatch(path):
        return f'"{path}"'
    return f"<a path, digest {hashlib.sha256(path.encode(errors='surrogatepass')).hexdigest()[:8]}..>"


def said(refused: Collection[Refused]) -> str:
    """The refused writes in the runner's words: how many each refuser refused and the first of their paths; empty for none."""
    parts = []
    for by, who in BY.items():
        paths = [each.path for each in refused if each.by == by]
        if not paths:
            continue
        more = f" and {len(paths) - LISTED} more" if len(paths) > LISTED else ""
        count = "1 write" if len(paths) == 1 else f"{len(paths)} writes"
        parts.append(f"{count} refused by {who}: {', '.join(map(_token, paths[:LISTED]))}{more}")
    return "; ".join(parts)
