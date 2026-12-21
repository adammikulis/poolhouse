"""Dividing test files between workers: by recorded duration, weighted by free workers; Mac-only files stay.

CI's shards and a split run on the pool's devices are the same division: ``split`` over targets, from the one durations
file, ``tests/ci-durations.json`` (seconds per test file, rewritten by ``scripts/ci_shards.py record``).
"""

from __future__ import annotations

import json
import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse.files import write_json

DURATIONS = "tests/ci-durations.json"
DEFAULT_S = 10.0
LOCAL_ONLY = re.compile(r"""["']darwin["']|sandbox-exec|seatbelt|launchctl|osascript""", re.IGNORECASE)


@dataclass(frozen=True)
class Target:
    """One device a run may use: its name, the workers it can spare and the fixed cost of using it."""

    name: str
    workers: int
    setup_s: float = 0.0


def local_only(root: Path, name: str) -> bool:
    """Whether the test file mentions something only a Mac has (read from the file itself)."""
    try:
        return bool(LOCAL_ONLY.search((root / name).read_text(errors="replace")))
    except OSError:
        return True


def load(root: Path) -> dict[str, float]:
    """The recorded seconds per test file of the tree at ``root``; empty when the file is missing or unreadable."""
    try:
        files = json.loads((root / DURATIONS).read_text(encoding="utf-8"))["files"]
        return {name: float(seconds) for name, seconds in files.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def write(root: Path, seconds: dict[str, float]) -> None:
    """The durations file: one file per line, sorted, to a tenth of a second."""
    rows = {name: round(value, 1) for name, value in sorted(seconds.items())}
    write_json(root / DURATIONS, {"files": rows}, indent=1)


def weights(files: Sequence[str], recorded: dict[str, float]) -> dict[str, float]:
    """Seconds for each of ``files``: the recorded value, else the median of the recorded ones, else ``DEFAULT_S``."""
    known = [recorded[name] for name in files if name in recorded]
    fallback = statistics.median(known) if known else DEFAULT_S
    return {name: recorded.get(name, fallback) for name in files}


def split(files: Sequence[str], targets: Sequence[Target], recorded: dict[str, float],
          stay: frozenset[str] | set[str] = frozenset()) -> dict[str, list[str]]:
    """Give each file to the target that would finish it soonest, longest files first; every target is a key, sorted files each.

    ``targets[0]`` is this machine; files in ``stay`` go there and still count toward its load.
    """
    seconds = weights(files, recorded)
    plan: dict[str, list[str]] = {t.name: [] for t in targets}
    load_s = {t.name: t.setup_s for t in targets}
    here = targets[0]
    for name in files:
        if name in stay:
            plan[here.name].append(name)
            load_s[here.name] += seconds[name] / max(1, here.workers)
    for name in sorted((f for f in files if f not in stay), key=lambda f: (-seconds[f], f)):
        best = min(targets, key=lambda t: load_s[t.name] + seconds[name] / max(1, t.workers))
        plan[best.name].append(name)
        load_s[best.name] += seconds[name] / max(1, best.workers)
    return {name: sorted(got) for name, got in plan.items()}
