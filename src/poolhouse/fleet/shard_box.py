"""The box a received test run starts in: the fence of a test run (`isolation.test_fence`), where this device has one.

A member's tree is code that runs as this device's user, so it must not read this device's keys and credentials: the fence refuses a run the
credential folders and files, Poolhouse's own state, the keychain and the agent sockets, and gives it a home, temporary folder and Poolhouse
state of its own and an environment made from an allow-list. It allows all else, the GPU among it, so the tests run. Only macOS has a fence
(Seatbelt). A device that has none says so to the node (`--shard-boxed` is left out, `node_supervise.shard_places`), which then takes no
test run from anybody, and the device still sends its own.
"""

from __future__ import annotations

import importlib
import os
import secrets
import sys
from pathlib import Path
from types import ModuleType

__all__ = ["Box", "boxes", "open_box"]

FENCE = "poolhouse.isolation.test_fence"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _fence() -> ModuleType | None:
    """The fence module where this device can apply it: macOS, with ``sandbox-exec``, from a checkout that has the fence; None otherwise."""
    if sys.platform != "darwin" or not os.access(SANDBOX_EXEC, os.X_OK):
        return None
    try:
        return importlib.import_module(FENCE)
    except ImportError:
        return None


def boxes() -> bool:
    """Whether a received test run on this device can be fenced."""
    return _fence() is not None


class Box:
    """One run's fence: its folders are under ``root``, which also holds the tree, the log and the result of the run."""

    def __init__(self, module: ModuleType, root: Path) -> None:
        self.module = module
        self.fence = module.Fence(root)
        self.token = f"{os.getpid()}-{secrets.token_hex(4)}"
        """The name of the run to the fence: every process of it is known by this."""
        self.root = self.fence.root
        """The real path of the run's folder, which is what its profile allows it to write."""

    def environment(self, tree: Path) -> dict[str, str]:
        """The run's environment: the fence's allow-list, with its own home, temporary folder and Poolhouse state, and nothing the sender or this device's
        user holds besides."""
        return self.module.environment(self.fence, tree, self.token)

    def wrapped(self, argv: list[str]) -> list[str]:
        """``argv`` under the fence's profile."""
        return self.module.wrapped(argv, self.fence, self.token)

    def close(self) -> None:
        """Remove what the fence made outside the run's folder."""
        self.fence.close()


def open_box(root: Path) -> Box | None:
    """The fence for a run whose folder is ``root``; None where this device has none (the node takes no run then: `boxes`)."""
    module = _fence()
    return Box(module, root) if module else None
