"""The box a received test run starts in: the fence of a test run (`isolation.test_fence`), where this device has one.

A member's tree is code that runs as this device's user, so it must not read this device's keys and credentials: the fence refuses a run the
credential folders and files, Poolhouse's own state, the keychain services and the agent sockets, and gives it a home, temporary folder and
Poolhouse state of its own and an environment made from an allow-list. It allows all else, the GPU among it, so the tests run. Only macOS has a
fence (Seatbelt). A device that has none says so to the node (`--shard-boxed` is left out, `node_supervise.shard_places`), which then takes no
test run from anybody, and the device still sends its own. The executor fails closed as well: a run that cannot be boxed is refused, never run.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import secrets
import sys
import time
from pathlib import Path
from types import ModuleType

import psutil

from poolhouse import procscan

__all__ = ["UNFENCED", "Box", "Unboxed", "boxes", "open_box"]

FENCE = "poolhouse.isolation.test_fence"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SWEEPS = 25
"""How many scans for the processes that carry a run's mark are made before the run is said to have left one alive."""
SETTLE_S = 0.1
"""The pause between two of those scans."""
UNFENCED = False
"""Set by the executor's own tests, in their process, so that they can run a stub runner where there is no fence. Nothing else sets it: the node
starts the executor with no way to, so a run is never started unfenced on a device that was told to box."""


class Unboxed(RuntimeError):
    """The run cannot be boxed here, or a process of it could not be ended: it is refused, with this reason."""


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

    def carries(self, process: psutil.Process) -> bool:
        """Whether ``process`` runs under the profile of this run, in whatever session or group it detached into (the kernel says: `test_fence.marked`)."""
        try:
            if hasattr(os, "getuid") and process.uids().real != os.getuid():   # the run is this account's: another account's processes are not asked about
                return False
            return bool(self.module.marked(process.pid, self.token))
        except (psutil.Error, OSError, ValueError, AttributeError):
            return False

    def end(self) -> None:
        """End every process that carries the run's mark, before anything the run wrote is read: a process that detached from the run's group
        (a new session, a daemon) would otherwise change a file after it was judged. Scans again until two scans, a moment apart, find none (a
        process one of them was ending may have started another). Raises `Unboxed` when one will not end."""
        clean = 0
        for _ in range(SWEEPS):
            mine = [process for process, _ in procscan.readable(["pid"]) if process.pid != os.getpid() and self.carries(process)]
            if not mine:
                clean += 1
                if clean == 2:
                    return
                time.sleep(SETTLE_S)
                continue
            clean = 0
            for process in mine:
                with contextlib.suppress(psutil.Error):
                    process.kill()
            psutil.wait_procs(mine, timeout=2)
            time.sleep(SETTLE_S)
        raise Unboxed("a process of the run would not end, so nothing it wrote is read")

    def close(self) -> None:
        """Remove what the fence made outside the run's folder."""
        self.fence.close()


def open_box(root: Path) -> Box | None:
    """The fence for a run whose folder is ``root``. Raises `Unboxed` where this device has none, unless the executor's own tests allowed it
    (`UNFENCED`), when it is None."""
    module = _fence()
    if module is not None:
        return Box(module, root)
    if UNFENCED:
        return None
    raise Unboxed("this device cannot box this run, so it was not run")
