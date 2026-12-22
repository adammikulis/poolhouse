"""How `poolhouse test` (`poolhouse.test_cli`) is started: its words, the checkout's runner and the environment both need. Standard
library only, so every layer that starts a test run may import it."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

RUNNER = Path("scripts") / "testrun.py"
"""Where a checkout keeps its test runner: a module with ``main(argv)``, started by this command and by nothing else."""
BOX = "POOLHOUSE_TESTS"
"""In a coding box, the client's command line as JSON, to which a test command is appended (`isolation.environment`)."""


def command(*words: str, python: str = "") -> list[str]:
    """The command line that runs ``poolhouse test WORDS`` under ``python`` (this interpreter); run it with `environment`."""
    return [python or sys.executable, "-P", "-m", "poolhouse.cli", "test", *words]


def carries(root: Path) -> bool:
    """Whether the checkout ``root`` holds this package and command in its own ``src``."""
    return (root / "src" / "poolhouse" / "test_cli.py").is_file()


def source() -> Path | None:
    """The ``src`` folder this process loaded the package from, which a run it starts needs on its path; None for an installed package,
    which is found without it."""
    loaded = Path(__file__).resolve().parents[1]
    return loaded if loaded.name == "src" else None


def source_reads() -> tuple[Path, ...]:
    """What a fenced run started from a source checkout has to read of it: `source`, which holds the package, and the ``pyproject.toml``
    beside it, which declares its commands (`poolhouse.cli`); nothing for an installed package."""
    found = source()
    return (found, found.parent / "pyproject.toml") if found else ()


def environment(root: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """``base`` (this process's environment) with the package to run first on ``PYTHONPATH``: the ``src`` of the checkout ``root`` where
    it holds this command, else `source`."""
    env = dict(os.environ if base is None else base)
    folder = root / "src" if carries(root) else source()
    if folder is not None:
        env["PYTHONPATH"] = os.pathsep.join(each for each in (str(folder), env.get("PYTHONPATH", "")) if each)
    return env
