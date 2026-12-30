"""Plain functions that more than one serve test file defined identically."""
import os
from pathlib import Path

from poolhouse.sentinel import permit
from poolhouse.serve.broker import Ask


def ask(model: str, pid: int, purpose: str = "chat", **spec) -> Ask:
    return Ask(purpose=purpose, models=(model,), pid=pid, label=f"pid {pid}",
               spec={"context": 512, **spec})


def ask_path(path: Path, label: str = "test") -> Ask:
    """A chat lease of the model file at ``path``, asked by this process under ``label``."""
    return Ask(purpose="chat", models=(str(path),), pid=os.getpid(), label=label, spec={"context": 512})


def release_permit(record):
    return permit.mint("release", record.id, env={})
