"""Shared ask helper for serve broker tests."""

from __future__ import annotations

import os
from pathlib import Path

from poolhouse.serve.broker import Ask


def ask(model: str, pid: int, purpose: str = "chat", **spec) -> Ask:
    """Create an Ask with the given model, pid, purpose, and additional spec options."""
    return Ask(purpose=purpose, models=(model,), pid=pid, label=f"pid {pid}",
               spec={"context": 512, **spec})


def ask_path(path: Path, label: str | None = None) -> Ask:
    """Create an Ask from a model file path, using the current process pid."""
    if label is None:
        label = f"pid {os.getpid()}"
    return Ask(purpose="chat", models=(str(path),), pid=os.getpid(), label=label,
               spec={"context": 512})
