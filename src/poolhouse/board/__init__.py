"""The client of the node: sockets, tokens and the board methods, for the CLI, the hooks and agents.

This package is also the public ``ph.board`` (docs/api.md): calling it, ``ph.board(...)``, is `connect`.
"""

from __future__ import annotations

import sys
import types
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from poolhouse import lazy

# Names resolve on first use: importing one submodule of this package (`poolhouse.board.client`, `poolhouse.board.session`)
# must not load the manager, the node's clients and everything they import (`public` and through it `autoapprove`, `presence`, `grants`).
if TYPE_CHECKING:  # what the names below resolve to, for readers and type checkers; `_HOME` is what runs
    from poolhouse.board.public import (
        Agent,
        Approval,
        Ask,
        Board,
        Claim,
        Message,
        Note,
        PostedJob,
        connect,
        register,
    )

_HOME = {
    "Agent": ("poolhouse.board.public", "Agent"),
    "Approval": ("poolhouse.board.public", "Approval"),
    "Ask": ("poolhouse.board.public", "Ask"),
    "Board": ("poolhouse.board.public", "Board"),
    "Claim": ("poolhouse.board.public", "Claim"),
    "Message": ("poolhouse.board.public", "Message"),
    "Note": ("poolhouse.board.public", "Note"),
    "PostedJob": ("poolhouse.board.public", "PostedJob"),
    "connect": ("poolhouse.board.public", "connect"),
    "register": ("poolhouse.board.public", "register"),
}

__all__ = ["Agent", "Approval", "Ask", "Board", "Claim", "Message", "Note", "PostedJob", "connect", "register"]

_export, __dir__ = lazy.exports(__name__, globals(), _HOME)


def __getattr__(name: str) -> Any:
    """An exported name, or a submodule: callers read `board.client` and `board.session` after importing only the
    package, and a module below the client relies on reading them late (importing one at its top is a cycle)."""
    if find_spec(f"{__name__}.{name}") is not None:
        return lazy.load(f"{__name__}.{name}")
    return _export(name)


class _CallableBoard(types.ModuleType):
    """The package as the public entry: ``ph.board(agent=...)`` connects."""

    def __call__(self, **where: Any) -> Board:
        return sys.modules[__name__].connect(**where)


sys.modules[__name__].__class__ = _CallableBoard
