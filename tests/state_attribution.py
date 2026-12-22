"""Who wrote under the real state root while the session ran, and what that means for the run.

The rule (``tests/README.md``, "Writes under the real state root"): a changed file that no
existing attribution explains and that is not a zero-byte ``*.lock`` is a failure when no other
live poolhouse process was seen at the start or the end of the run, and a warning, naming the
files and the writers, when one was. A change under ``node/`` is judged by writer first
(``tests/node_attribution.py``): one the live node made for another agent's session is left out,
and one this run caused fails whoever else is live.
"""

from __future__ import annotations

import json
import os
import warnings
from collections.abc import Callable
from pathlib import Path

import psutil
from node_attribution import Judgement, NodeWatch

from poolhouse import procscan

Row = tuple[int, str]  # pid, command line
FIXED_WRITERS = "POOLHOUSE_TEST_OTHER_WRITERS"


def _is_poolhouse(argv: list[str]) -> bool:
    """A process started as a poolhouse console script or as ``python -m poolhouse...``; `poolhouse test` is a test run, not one."""
    if any(Path(a).name.removesuffix(".exe") in ("poolhouse", "poolhouse.cli") and argv[i + 1:i + 2] == ["test"] for i, a in enumerate(argv[:5])):
        return False
    heads = [Path(a).name for a in argv[:3]]
    if any(h.startswith("poolhouse") for h in heads):
        return True
    return any(a == "-m" and i + 1 < len(argv) and argv[i + 1].startswith("poolhouse")
               for i, a in enumerate(argv))


def session_tree() -> set[int]:
    """This process, its ancestors that are part of the same test run, and their descendants."""
    me = psutil.Process()
    top = me
    try:
        for parent in me.parents():
            line = " ".join(parent.cmdline())
            if not any(word in line for word in ("pytest", "poolhouse.cli test", "poolhouse test", "testslots")):
                break
            top = parent
        return {top.pid, me.pid, *(p.pid for p in top.children(recursive=True))}
    except (psutil.Error, PermissionError, SystemError):   # a sandbox lists no processes
        return {me.pid} if top is me else {top.pid, me.pid}


def live_poolhouse_processes() -> list[Row]:
    """Every live poolhouse process outside this test session; a test fixes the answer by
    putting a JSON list of ``[pid, command line]`` in ``POOLHOUSE_TEST_OTHER_WRITERS``."""
    if (fixed := os.environ.get(FIXED_WRITERS)) is not None:
        return [(int(pid), str(line)) for pid, line in json.loads(fixed)]
    ours = session_tree()
    try:
        listed = procscan.readable(["pid", "cmdline"])
    except PermissionError:   # a sandbox lists no processes
        return []
    return [(info["pid"], " ".join(info["cmdline"])[:120]) for _proc, info in listed
            if info.get("cmdline") and info["pid"] not in ours and info["pid"] != os.getpid() and _is_poolhouse(info["cmdline"])]


def _empty_lock(root: Path, name: str) -> bool:
    if not name.endswith(".lock"):
        return False
    try:
        return (root / name).lstat().st_size == 0
    except OSError:
        return True  # gone: a lock released


class Watch:
    """Snapshot ``root`` and the other live writers now; ``settle`` judges at the end."""

    def __init__(self, root: Path, mtimes: Callable[[Path], dict[str, int]],
                 changes: Callable[[dict, dict], list[str]],
                 processes: Callable[[], list[Row]] = live_poolhouse_processes,
                 attribute: Callable[[list[str]], Judgement] | None = None) -> None:
        self.root, self.mtimes, self.changes, self.processes = root, mtimes, changes, processes
        self.attribute, self.refusals = attribute, dict[str, str]()
        self.writers = dict(self.processes())
        self.before = self.mtimes(root)

    def verdict(self) -> tuple[list[str], list[str], dict[int, str]]:
        """``(failures, warnings, writers)`` for what changed since construction. ``attribute`` names the changes
        that are another writer's (left out) and the ones this run caused (failures even with other writers live)."""
        written = [n for n in self.changes(self.before, self.mtimes(self.root))
                   if not _empty_lock(self.root, n)]
        writers = {**self.writers, **dict(self.processes())} if written else dict(self.writers)   # listing every process costs seconds
        excused, self.refusals = self.attribute(written) if self.attribute and written else (set(), {})
        kept = [n for n in written if n not in excused]
        failed = [n for n in kept if n in self.refusals or not writers]
        return failed, [n for n in kept if n not in failed], writers

    def settle(self) -> str:
        """Warn once for a possibly external write; return the failure message, or ``""``."""
        failed, possible, writers = self.verdict()
        if possible:
            seen = "; ".join(f"{pid} {line}" for pid, line in sorted(writers.items())[:5])
            warnings.warn(f"the real state root {self.root} changed during the run, with other "
                          f"poolhouse processes live ({seen}): " + ", ".join(possible[:20]),
                          stacklevel=2)
        if failed:
            return (f"the real state root {self.root} was written during the run: "
                    + ", ".join(f"{n} ({self.refusals[n]})" if n in self.refusals else n for n in failed[:20]))
        return ""


def attributing(root: Path) -> Callable[[list[str]], Judgement]:
    """The judgement of what changes under the node directory of ``root`` from now on."""
    return NodeWatch(root).judge
