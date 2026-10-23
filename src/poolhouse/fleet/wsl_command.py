"""Commands and bounded reads in the chosen Windows WSL distribution."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable


class WSLError(RuntimeError):
    """The WSL application runtime could not start."""


def command(*args: str) -> list[str]:
    """A command in the selected WSL distribution."""
    executable = shutil.which("wsl.exe")
    if not executable:
        raise WSLError("Install Ubuntu with WSL, then run poolhouse again.")
    distro = os.environ.get("POOLHOUSE_WSL_DISTRO", "Ubuntu")
    return [executable, "--distribution", distro, "--exec", *args]


def read(*args: str, argv: Callable[..., list[str]] = command) -> str:
    """Read one command's output from the chosen WSL distribution."""
    done = subprocess.run(argv(*args), capture_output=True, text=True, encoding="utf-8", timeout=60)
    if done.returncode:
        detail = (done.stderr or done.stdout).strip().replace("\x00", "")
        raise WSLError(f"WSL could not run {args[0]}: {detail}")
    return done.stdout.strip()
