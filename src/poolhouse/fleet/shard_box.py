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

__all__ = ["Box", "Unboxed", "boxes", "needs_fence", "open_box"]

FENCE = "poolhouse.isolation.test_fence"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"

def _fence() -> ModuleType | None:
    """The fence module where this device can apply it: macOS, with ``sandbox-exec``, in an installation that has the fence; None otherwise."""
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

    def __init__(self, module: ModuleType, root: Path, reads: tuple[str, ...] = ()) -> None:
        self.module = module
        self.fence = module.Fence(root, slots=root / "slots", reads=reads)  # its own broker folder: the account's is not one a received run writes
        self.temp = self.fence.temp
        """The run's temporary folder, which is outside ``root`` on a Mac: what the run writes there counts against its caps too."""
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


class Unboxed(OSError):
    """This device fences a received run and cannot apply the fence now."""


def needs_fence() -> bool:
    """Whether a received run on this platform is fenced: macOS has the fence of test runs; the other platforms have none to apply."""
    return sys.platform == "darwin"


def open_box(root: Path, reads: tuple[str, ...] = ()) -> Box | None:
    """Return the platform fence; None on a platform that has no fence; raise `Unboxed` where it has one it cannot apply now, so that a received
    run never starts unfenced on a platform that fences."""
    module = _fence()
    if module is not None:
        return Box(module, root, reads)
    if needs_fence():
        raise Unboxed("this Mac runs a received test only inside the fence of test runs, and the fence cannot be applied here: "
                      f"{SANDBOX_EXEC} and the fence module {FENCE} are both needed")
    return None
