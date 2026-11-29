"""Where hooks keep their small per-session memory."""

from __future__ import annotations

from pathlib import Path

import shell_identity


def state_dir() -> Path:
    """Where hooks keep their small per-session memory (attention shown), made private to the user: the folder
    `poolhouse.shellcalls.state_dir` names, so the recorder of a review verdict reads where the hooks write."""
    path = shell_identity.calls.state_dir()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path
