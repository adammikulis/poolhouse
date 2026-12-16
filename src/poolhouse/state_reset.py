"""The install-time reset of the one-job rename (docs/design-job-rename.md, Install-time reset).

The first start of the runtime that carries the rename finds the state root without this build's generation mark. Nothing of the old
state is read or converted: the folders of the retired names, the job store, the board (the workspace messages, the backlog ledger and
the node's replicas and charter) are removed, the mark is written, and the device has no pool until `poolhouse pool found` makes a new
one. The reset waits while any job is running (it never ends one) and tries again at the next start. A state root that holds nothing
only gets the mark.
"""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path

from poolhouse import jobs
from poolhouse.files import write_text

__all__ = ["CLEARED", "GENERATION", "MARK", "apply", "pending"]

MARK = "generation"
"""The file of the state root that names the build's generation of state."""
GENERATION = "one-job-1"
"""The generation the one-job rename writes: a state root that names another, or none, is cleared once."""
CLEARED = ("cards", "delegate-queue", "delegates", "jobs", "workspace", "backlog", "node")
"""The folders removed: the retired names (`retired = true` in contracts/state-folders.toml), the job store of the old build, the board
of the old pool and the backlog's ledger of the old job files."""


def pending(root: Path) -> bool:
    """Whether the state root ``root`` has not yet been marked with this build's generation."""
    with contextlib.suppress(OSError):
        return (root / MARK).read_text(encoding="utf-8").strip() != GENERATION
    return True


def _running(root: Path) -> bool:
    """Whether a job under ``root`` is running; one whose record cannot be read is not."""
    try:
        return any(jobs.standing(job) == "running" for job in jobs.listed(home=root / "jobs"))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def apply(root: Path) -> list[str]:
    """Clear the old state under ``root`` once; the names removed, empty when nothing was, or when a running job made it wait."""
    if not pending(root):
        return []
    if _running(root):
        return []
    gone = []
    for name in CLEARED:
        path = root / name
        if path.is_symlink() or path.is_file():
            path.unlink()
            gone.append(name)
        elif path.is_dir():
            shutil.rmtree(path)
            gone.append(name)
    root.mkdir(parents=True, exist_ok=True)
    write_text(root / MARK, GENERATION + "\n")
    return gone
