"""What one process shows about itself, each part read when first asked for and kept: the evidence `poolhouse.strays` judges an orphan by.

``None`` means the part cannot be read, which is never evidence against a process (macOS shows no environment of its own programs).
"""

from __future__ import annotations

import getpass
import os
import socket
from collections.abc import Callable
from functools import cached_property
from typing import Any, NamedTuple

import psutil

from poolhouse import procscan

__all__ = ["Facts", "Sockets", "mine"]


class Sockets(NamedTuple):
    """What a process has open to others: whether it listens (a TCP port or a named local socket), whether somebody is connected to it,
    whether it holds a connection it made, and whether it holds a local socket at all."""

    listens: bool
    clients: bool
    calls: bool
    local: bool
    """macOS shows no address and no state of the connecting end of a local socket, so holding one is all there is to see."""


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
    def sockets(self) -> Sockets | None:
        found = self._read(lambda process: process.net_connections(kind="all"))
        if found is None:
            return None
        ports = {each.laddr.port for each in found if each.status == psutil.CONN_LISTEN}
        local = [each.laddr for each in found if each.family == getattr(socket, "AF_UNIX", None)]
        named = [each for each in local if each]
        connected = [each for each in found if each.status == psutil.CONN_ESTABLISHED]
        accepted = len(named) > len(set(named))   # an accepted connection of a local socket carries the name it listens on
        return Sockets(bool(ports or named), accepted or any(each.laddr.port in ports for each in connected),
                       any(each.laddr.port not in ports for each in connected), bool(local))
