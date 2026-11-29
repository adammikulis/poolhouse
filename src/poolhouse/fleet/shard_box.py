"""Optional macOS fence for tests received from invited pool members.

Other platforms execute the test as the device user with a cleaned environment and scratch checkout.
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
    """One run's fence: its folders are under ``root``, which also holds the tree and the junit file the run writes, and nothing else of ours."""

    def __init__(self, module: ModuleType, root: Path) -> None:
        self.module = module
        self.fence = module.Fence(root)
        self.token = f"{os.getpid()}-{secrets.token_hex(4)}"
        """The profile name for this run."""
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
    """Return the platform fence, or None when no fence is available."""
    module = _fence()
    if module is not None:
        return Box(module, root)
    return None
