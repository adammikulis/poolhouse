"""Processes a test run left working in a checkout, and stopping them.

A process is a leftover of a test when a test started it (pytest's variables in its environment, or pytest's temporary folder or a
test node's state folder in its command line), it works in the checkout or runs a program from inside it (a node built there), and it is
shown to be an orphan: no test run works in the checkout or is above it, and what started it has ended or is itself such a leftover.
Nothing else is ever signalled: a process no test started, or whose starter still runs, is somebody's work. This process and those above it
are never counted.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

import psutil

from poolhouse import procscan

__all__ = ["found", "from_a_test", "own", "stop"]

RUNNERS = ("pytest", "py.test")
FRONT_DOOR = ("poolhouse", "poolhouse.exe")
"""The names of the command whose `test` word runs a checkout's tests (`poolhouse.test_cli`)."""
VARIABLES = ("PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PYTEST_VERSION")
NODE_STATE = re.compile(r"(?:/private)?/tmp/ml[a-z0-9_-]{8,}/node(?:/|$)")
"""A test node's state folder as the node fixtures make it: `ml`, `mkdtemp`'s eight characters or more, then `node`."""
PYTEST_FOLDER = "pytest-of-"


def own() -> frozenset[int]:
    """This process and every process above it: the session that asks."""
    try:
        return frozenset({os.getpid(), *(each.pid for each in psutil.Process().parents())})
    except procscan.UNREADABLE:
        return frozenset({os.getpid()})


def _runs_tests(command: list[str]) -> bool:
    """Whether a command line is a test run: pytest, or the project's test runner."""
    words = [word.replace("\\", "/") for word in command[:6]]
    return any(Path(word).name in RUNNERS for word in words[:4]) or any(
        following == "test" and (word == "poolhouse.cli" or Path(word).name in FRONT_DOOR) for word, following in itertools.pairwise(words))


def from_a_test(command: Sequence[str], environment: Mapping[str, str]) -> bool:
    """Whether a test started the process with this command line and environment."""
    return any(PYTEST_FOLDER in word or NODE_STATE.match(word) for word in command) or any(name in environment for name in VARIABLES)


def _from_a_test(process: psutil.Process, command: list[str]) -> bool:
    try:
        environment = process.environ()
    except procscan.UNREADABLE:
        environment = {}
    return from_a_test(command, environment)


def _runs_from(info: dict, base: str) -> bool:
    """Whether the program of a process lies inside ``base``."""
    command = info.get("cmdline") or []
    return procscan.under(info.get("exe"), base) or procscan.under(command[0] if command else None, base)


def _under_a_run(pid: int, table: dict[int, tuple[psutil.Process, dict]]) -> bool:
    """Whether a test run is above the process ``pid``."""
    seen: set[int] = set()
    while pid in table and pid > 1 and pid not in seen:
        seen.add(pid)
        pid = table[pid][1].get("ppid") or 0
        if pid in table and _runs_tests(table[pid][1].get("cmdline") or []):
            return True
    return False


def _orphaned(pid: int, table: dict[int, tuple[psutil.Process, dict]], leftover: Collection[int]) -> bool:
    """Whether what started ``pid`` has ended: only other leftovers stand between it and the system's first process or a starter that is gone."""
    seen: set[int] = set()
    while pid not in seen:
        seen.add(pid)
        parent = table[pid][1].get("ppid")
        if parent is None:    # not readable: nothing is shown about it
            return False
        if parent <= 1 or not psutil.pid_exists(parent):
            return True
        if parent not in leftover:
            return False
        pid = parent
    return False


def found(path: Path | str) -> list[psutil.Process]:
    """The processes test runs left working in the checkout ``path``; none while a test run works in it."""
    base, mine = str(Path(path).resolve()), own()
    table = {process.pid: (process, info) for process, info in procscan.readable(["pid", "ppid", "cwd", "cmdline", "exe"])}
    others = [(process, info) for pid, (process, info) in table.items() if pid not in mine]
    if any(_runs_tests(command := info.get("cmdline") or []) and (procscan.under(info.get("cwd"), base) or any(base + os.sep in w for w in command))
           for _process, info in others):
        return []
    left = {process.pid: process for process, info in others
            if (procscan.under(info.get("cwd"), base) or _runs_from(info, base)) and _from_a_test(process, info.get("cmdline") or [])
            and not _under_a_run(process.pid, table)}
    return [process for pid, process in left.items() if _orphaned(pid, table, left)]


def stop(path: Path | str, grace_s: float = procscan.GRACE_S) -> list[str]:
    """Stop the leftover test processes of ``path``, by asking and then by force; `procscan.process_line` of each that was signalled."""
    said: dict[int, str] = {}
    for process in (left := found(path)):
        with contextlib.suppress(*procscan.UNREADABLE):
            said[process.pid] = procscan.process_line(process)
    return [said[process.pid] for process in procscan.end([process for process in left if process.pid in said], grace_s)]
