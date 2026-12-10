"""Processes a test run left working in a checkout, and stopping them.

A process is a leftover of a test when its working directory is inside the checkout, a test started it (pytest's variables in its
environment, or pytest's temporary folder or a test node's state folder in its command line) and no test run owns it any more: no
test run works in the checkout and none is above the process. A process that runs a program from inside the checkout (a node built there)
is a leftover whoever started it: the checkout is going away. This process and those above it are never counted.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import psutil

from poolhouse import procscan

__all__ = ["found", "own", "stop"]

RUNNERS = ("pytest", "py.test")
VARIABLES = ("PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PYTEST_VERSION")
NODE_STATE = re.compile(r"(?:/private)?/tmp/ml[a-z0-9_-]{8,}/node(?:/|$)")
"""A test node's state folder as the node fixtures make it: `ml`, `mkdtemp`'s eight characters or more, then `node`."""
PYTEST_FOLDER = "pytest-of-"
GRACE_S = 5.0


def own() -> frozenset[int]:
    """This process and every process above it: the session that asks."""
    try:
        return frozenset({os.getpid(), *(each.pid for each in psutil.Process().parents())})
    except procscan.UNREADABLE:
        return frozenset({os.getpid()})


def _inside(value: str | None, base: str) -> bool:
    return bool(value) and (value == base or str(value).startswith(base + os.sep))


def _runs_tests(command: list[str]) -> bool:
    """Whether a command line is a test run: pytest, or the project's test runner."""
    return (any(Path(word).name in RUNNERS for word in command[:4])
            or any(word.replace("\\", "/").endswith("scripts/test") for word in command[:4]))


def _from_a_test(process: psutil.Process, command: list[str]) -> bool:
    if any(PYTEST_FOLDER in word or NODE_STATE.match(word) for word in command):
        return True
    try:
        environment = process.environ()
    except procscan.UNREADABLE:
        return False
    return any(name in environment for name in VARIABLES)


def _runs_from(info: dict, base: str) -> bool:
    """Whether the program of a process lies inside ``base``."""
    command = info.get("cmdline") or []
    return _inside(info.get("exe"), base) or _inside(command[0] if command else None, base)


def _under_a_run(pid: int, table: dict[int, tuple[psutil.Process, dict]]) -> bool:
    """Whether a test run is above the process ``pid``."""
    seen: set[int] = set()
    while pid in table and pid > 1 and pid not in seen:
        seen.add(pid)
        pid = table[pid][1].get("ppid") or 0
        if pid in table and _runs_tests(table[pid][1].get("cmdline") or []):
            return True
    return False


def found(path: Path | str) -> list[psutil.Process]:
    """The processes test runs left working in the checkout ``path``; none while a test run works in it."""
    base, mine = str(Path(path).resolve()), own()
    table = {process.pid: (process, info) for process, info in procscan.readable(["pid", "ppid", "cwd", "cmdline", "exe"])}
    others = [(process, info) for pid, (process, info) in table.items() if pid not in mine]
    if any(_runs_tests(command := info.get("cmdline") or []) and (_inside(info.get("cwd"), base) or any(base + os.sep in w for w in command))
           for _process, info in others):
        return []
    return [process for process, info in others
            if ((_inside(info.get("cwd"), base) and _from_a_test(process, info.get("cmdline") or [])) or _runs_from(info, base))
            and not _under_a_run(process.pid, table)]


def stop(path: Path | str, grace_s: float = GRACE_S) -> list[str]:
    """Stop the leftover test processes of ``path``, by asking and then by force; ``pid command`` of each that was signalled."""
    signalled: list[tuple[psutil.Process, str]] = []
    for process in found(path):
        try:
            said = f"{process.pid} {' '.join(process.cmdline())[:120]}"
            process.terminate()    # psutil refuses a pid that another process has taken since the listing
        except procscan.UNREADABLE:
            continue
        signalled.append((process, said))
    _, alive = psutil.wait_procs([process for process, _ in signalled], timeout=grace_s)
    for process in alive:
        try:
            process.kill()
        except procscan.UNREADABLE:
            continue
    psutil.wait_procs(alive, timeout=grace_s)
    return [said for _, said in signalled]
