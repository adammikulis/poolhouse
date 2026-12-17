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

import re
import shutil
from pathlib import Path

from poolhouse import jobs
from poolhouse.files import read_json, write_text
from poolhouse.fleet import runtime_paths

__all__ = ["CLEARED", "GENERATION", "MARK", "apply", "pending"]

MARK = "generation"
"""The file of the state root that names the build's generation of state."""
GENERATION = "one-job-1"
"""The generation the one-job rename writes: a state root that names another, or none, is cleared once."""
_RUN_FILE = re.compile(r"\d+\.(?:json|log)")
"""A file of a job's ``runs`` folder: a run's record or its log."""
CLEARED = ("cards", "delegate-queue", "delegates", "jobs", "workspace", "backlog", "node")
"""The folders removed: the retired names (`retired = true` in contracts/state-folders.toml), the job store of the old build, the board
of the old pool and the backlog's ledger of the old job files."""


def pending(root: Path) -> bool:
    """Whether the state root ``root`` has not yet been marked with this build's generation. A mark that is not there is not marked; a
    mark that cannot be read now (a transient error) is not taken for a missing one, so nothing is removed until the next start."""
    try:
        return (root / MARK).read_text(encoding="utf-8").strip() != GENERATION
    except FileNotFoundError:
        return True
    except OSError:
        return False


_SLACK = 2.0
"""Seconds a process may begin after the time a record names and still be its process: a record is written just after its process
starts, and a time stamp of a record is a whole second."""


def _lives(pid: int, began: float) -> bool:
    """Whether the process ``pid`` that a record began at ``began`` (seconds since the epoch, 0.0 when the record does not say) may
    still be that work. A number a record holds is reused once its process ends, so a live process that began clearly after the record
    did is another process and not the work; a process whose start cannot be read, or a record that names no start, cannot be told
    apart, and that is busy."""
    if jobs.ended(pid):
        return False
    now = jobs.started_at(pid)
    return not (began > 0 and now > 0 and now > began + _SLACK)


def _alive(record: object) -> bool:
    """Whether a record names a process (``pid``) that still lives and could be the one the record began: its ``process_started``, else
    its ``started`` time."""
    if not isinstance(record, dict):
        return False
    pid = record.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    began = record.get("process_started")
    if not isinstance(began, (int, float)) or isinstance(began, bool) or began <= 0:
        began = jobs.epoch(str(record.get("started") or ""))
    return _lives(pid, float(began))


def _running(store: Path, root: Path) -> bool:
    """Whether work of the old or the new build still runs: a job of the store that has no run yet, a run of it without an outcome whose
    process lives or has none yet (pid 0), a long command's record ``<kind>.json`` in the store, or an agent's ``job.json`` under ``delegates``. A record that cannot be read is not."""
    try:
        for job in jobs.listed(home=store):
            run = jobs.latest(job)
            if run is None or (not run.outcome and (run.pid <= 0 or _lives(run.pid, run.process_started or jobs.epoch(run.started)))):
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


def _is_job_folder(path: Path) -> bool:
    """Whether ``path`` is a job's folder and nothing else: its entries are exactly a ``job.json``, a ``runs`` folder of run files, and
    at most a ``job.lock`` and a ``watch.log``; any other entry (a ``src`` folder, a note) makes it somebody's folder, and it stays."""
    runs = path / "runs"
    if path.is_symlink() or not path.is_dir() or not (path / "job.json").is_file() or runs.is_symlink() or not runs.is_dir():
        return False
    try:
        if {each.name for each in path.iterdir()} - {"job.json", "runs", "job.lock", "watch.log"}:
            return False
        return all(_RUN_FILE.fullmatch(each.name) for each in runs.iterdir())
    except OSError:
        return False


def _clear_store(store: Path) -> bool:
    """Remove from a job store that is not ours alone the job folders (a ``job.json`` and a ``runs`` folder that holds only run files) and
    the ``<kind>.json`` records of the job kinds, and nothing else: the folder itself, every other file and every other folder stay."""
    done = True
    try:
        children = sorted(store.iterdir())
    except FileNotFoundError:
        return True
    except OSError:
        return False
    for child in children:
        if _is_job_folder(child) or (child.is_file() and not child.is_symlink() and child.suffix == ".json" and child.stem in jobs.KINDS):
            done = _remove(child) and done
    return done


def _clear_runner(root: Path, runner: Path) -> bool:
    """Remove the job runner's own records ``runner`` (`runtime_paths.runner_store`): the folder when it lies inside the state root, only
    the job folders and records of it when it was moved out (the folder and what else it holds stay); a link is removed as a link."""
    if runner.is_symlink() or not runner.resolve().is_relative_to(root.resolve()):
        return _remove(runner) if runner.is_symlink() else _clear_store(runner)
    return _remove(runner)


def apply(root: Path, store: Path | None = None, runner: Path | None = None) -> list[str]:
    """Clear the old state under ``root`` once (``store`` is the job store when it was moved); the names removed, empty when nothing was,
    or when a running process made it wait. A folder that cannot be removed stays, and the mark is not written. A moved store that is the
    state root or holds it makes the reset refuse: nothing is removed and no mark is written. ``runner`` is the job runner's store of
    records (`runtime_paths.runner_store`, under the daemon's folder, ``traind``, by default): it is cleared with the rest."""
    if not pending(root):
        return []
    held = store or root / "jobs"
    if store is not None and store.resolve() != (root / "jobs").resolve() and _unsafe(root, store):
        return []
    ours = runner or runtime_paths.runner_store(runtime_paths.files_root(root / "traind"))
    if _running(held, root) or (ours.exists() and _running(ours, root)):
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
    if (ours.exists() or ours.is_symlink()) and not _unsafe(root, ours):
        if _clear_runner(root, ours):
            gone.append("runner")
        else:
            kept = True
    if not kept:
        root.mkdir(parents=True, exist_ok=True)
        write_text(root / MARK, GENERATION + "\n")
    return gone
