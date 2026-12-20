"""What one process shows about itself, each part read when first asked for and kept: the evidence `poolhouse.strays` judges an orphan by.

``None`` means the part cannot be read, which is never evidence against a process (macOS shows no environment of its own programs).
"""

from __future__ import annotations

import getpass
import os
from collections.abc import Callable
from functools import cached_property
from typing import Any

import psutil

from poolhouse import procscan

__all__ = ["Facts", "mine"]


def mine(process: psutil.Process) -> bool:
    """Whether ``process`` is this account's; False when that cannot be read."""
    try:
        if hasattr(os, "getuid"):
            return process.uids().real == os.getuid()
        return process.username().rsplit("\\", 1)[-1].lower() == getpass.getuser().lower()
    except procscan.UNREADABLE:
        return False


class Facts:
    """The process ``pid``, as far as it shows itself."""

    def __init__(self, pid: int) -> None:
        self.pid = pid

    def _read(self, ask: Callable[[psutil.Process], Any]) -> Any:
        try:
            return ask(psutil.Process(self.pid))
        except procscan.UNREADABLE:
            return None

    @cached_property
    def mine(self) -> bool:
        return bool(self._read(mine))

    @cached_property
    def environment(self) -> dict[str, str] | None:
        return self._read(lambda process: process.environ()) or None

    @cached_property
    def cwd(self) -> str | None:
        return self._read(lambda process: process.cwd()) or None

    @cached_property
    def files(self) -> list[tuple[str, int]] | None:
        """The regular files it holds open, each with its descriptor (-1 where the system gives none)."""
        return self._read(lambda process: [(each.path, getattr(each, "fd", -1)) for each in process.open_files()])

    @cached_property
    def listens(self) -> bool:
        """Whether it listens on a TCP port; also True when its sockets cannot be read."""
        found = self._read(lambda process: [each.status for each in process.net_connections(kind="tcp")])
        return found is None or psutil.CONN_LISTEN in found
