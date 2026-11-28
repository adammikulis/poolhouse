"""A source checkout's own environments (``.venv``, ``venv``) run the checkout's source, never a copy of Poolhouse.

A wheel installed there stays at the commit it was built from, so the checkout's interpreter runs old code. `repair`, which
`poolhouse runtime ensure` runs, replaces each such copy with an editable install of the checkout. Only those two folders of the
checkout are looked at, and only when each is a virtual environment in its own right (no link leads to or out of it). With no copy
to replace, a few folders are read and nothing is run or written.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

from poolhouse import provision, runtime
from poolhouse.isolation.environments import PYTHON
from poolhouse.lock import only_one

__all__ = ["Repair", "repair"]


@dataclass(frozen=True, slots=True)
class Repair:
    """What became of one stale copy: whether it was replaced, and the line that says so or says why not."""

    ok: bool
    line: str


def repair(checkout: Path) -> list[Repair]:
    """Replace each copy of Poolhouse in ``checkout``'s own environments with an editable install of ``checkout``. A failure is
    returned with why, never raised; empty when there is nothing to replace or ``checkout`` is not Poolhouse's source."""
    if not (checkout / "src" / "poolhouse" / "__init__.py").is_file():
        return []
    stale = [environment for environment in _environments(checkout.resolve()) if _stale_version(environment) is not None]
    return [done for environment in stale if (done := _replaced(checkout.resolve(), environment)) is not None]


def _environments(checkout: Path) -> Iterator[Path]:
    """The virtual environments that are the checkout's own folders; ``checkout`` is resolved."""
    for name in PYTHON:
        environment = checkout / name
        if environment.resolve() == environment and (environment / "pyvenv.cfg").is_file():
            yield environment


def _stale_version(environment: Path) -> str | None:
    """The version of the Poolhouse distribution in ``environment`` that is not an editable install, or None."""
    held = [environment / "Lib" / "site-packages"] if os.name == "nt" else environment.glob("lib/python*/site-packages")
    for site in (each for each in held if each.is_dir() and each.resolve().is_relative_to(environment)):
        for found in metadata.distributions(name="poolhouse", path=[str(site)]):
            if not _editable(found):
                return str((found.metadata or {}).get("Version") or "of an unknown version")
    return None


def _editable(found: metadata.Distribution) -> bool:
    """Whether the installer recorded ``found`` as an editable install (PEP 610)."""
    try:
        return json.loads(found.read_text("direct_url.json") or "{}")["dir_info"]["editable"] is True
    except (ValueError, KeyError, TypeError):
        return False


def _replaced(checkout: Path, environment: Path) -> Repair | None:
    """Replace the copy in ``environment`` while nothing else installs there; None when another process has just replaced it."""
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    try:
        runtime.confine_tests(environment)
        with only_one(environment / provision.LOCK, wait=False, note="replacing a copy of Poolhouse"):
            version = _stale_version(environment)
            if version is None:
                return None
            copy = f"the stale copy of Poolhouse {version} in {environment}"
            done = provision.editable(python, checkout)
    except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        return Repair(False, f"the stale copy of Poolhouse in {environment} was not replaced: {_one_line(str(exc))}")
    if done.returncode or _stale_version(environment) is not None:
        said = _one_line(f"{done.stdout}\n{done.stderr}")
        return Repair(False, f"{copy} was not replaced (the installer exited {done.returncode}): {said}")
    return Repair(True, f"replaced {copy} with an editable install of {checkout}")


def _one_line(text: str) -> str:
    """The end of what an installer said, where its reason is, as one line."""
    return " | ".join([line.strip() for line in text.splitlines() if line.strip()][-12:])[-900:]
