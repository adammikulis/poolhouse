"""The install-time reset of the one-job rename (docs/design-job-rename.md, Install-time reset).

The first start of the runtime that carries the rename finds the state root without this build's generation mark. Nothing of the old
state is read or converted: the folders of the retired names, the job store, the board (the workspace messages, the backlog ledger and
the node's replicas and charter) are removed, the mark is written, and the device has no pool until `poolhouse pool found` makes a new
one. The reset waits while any process of the old build's work lives (a job of the new store, a long command's record `jobs/<kind>.json`
or an agent's record under `delegates/`, each with its pid): it never ends one, and tries again at the next start. A folder it cannot
remove stays, the mark is not written, and the next start tries again. A state root that holds nothing only gets the mark. The caller
holds the daemon's sole-instance lock, so no second start removes what the first has begun to write.
"""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path

from poolhouse import jobs
from poolhouse.files import read_json, write_text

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


def _alive(record: object) -> bool:
    """Whether a record names a process (``pid``) that still lives."""
    pid = record.get("pid") if isinstance(record, dict) else 0
    return isinstance(pid, int) and pid > 0 and not jobs.ended(pid)


def _running(store: Path, root: Path) -> bool:
    """Whether work of the old or the new build still runs: a run of the job store without an outcome whose process lives, a long
    command's record ``<kind>.json`` in the store, or an agent's ``job.json`` under ``delegates``. A record that cannot be read is not."""
    try:
        for job in jobs.listed(home=store):
            run = jobs.latest(job)
            if run is not None and not run.outcome and run.pid > 0 and not jobs.ended(run.pid):
                return True
        records = [*store.glob("*.json"), *(root / "delegates").glob("*/job.json")]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return any(_alive(read_json(path, None)) for path in records)


def _remove(path: Path) -> bool:
    """Remove ``path``; a path that is gone already is removed, and one that cannot be removed stays (False)."""
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    except FileNotFoundError:
        return not path.exists()
    except OSError:
        return False
    return True


def _unsafe(root: Path, store: Path) -> bool:
    """Whether a moved job store is, or holds, the state root: removing what a job store holds would remove the state root with it."""
    here, there = root.resolve(), store.resolve()
    return there == here or there in here.parents


def _clear_store(store: Path) -> bool:
    """Remove from a job store that is not ours alone the job folders (a child with a ``job.json``) and the ``<kind>.json`` records, and
    nothing else: the folder itself and every other file stay."""
    done = True
    try:
        children = sorted(store.iterdir())
    except FileNotFoundError:
        return True
    except OSError:
        return False
    for child in children:
        if (child.is_dir() and not child.is_symlink() and (child / "job.json").exists()) or (child.is_file() and child.suffix == ".json"):
            done = _remove(child) and done
    return done


def apply(root: Path, store: Path | None = None) -> list[str]:
    """Clear the old state under ``root`` once (``store`` is the job store when it was moved); the names removed, empty when nothing was,
    or when a running process made it wait. A folder that cannot be removed stays, and the mark is not written. A moved store that is the
    state root or holds it makes the reset refuse: nothing is removed and no mark is written."""
    if not pending(root):
        return []
    held = store or root / "jobs"
    if store is not None and store.resolve() != (root / "jobs").resolve() and _unsafe(root, store):
        return []
    if _running(held, root):
        return []
    moved = held.resolve() != (root / "jobs").resolve()
    gone, kept = [], False
    for name in CLEARED:
        path = held if name == "jobs" else root / name
        if path.exists() or path.is_symlink():
            if _clear_store(path) if name == "jobs" and moved else _remove(path):
                gone.append(name)
            else:
                kept = True
    if not kept:
        root.mkdir(parents=True, exist_ok=True)
        write_text(root / MARK, GENERATION + "\n")
    return gone
