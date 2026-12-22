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


def environment(root: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """``base`` (this process's environment) with the package to run first on ``PYTHONPATH``: the ``src`` of the checkout ``root`` where
    it holds this command, else the source folder this process loaded it from (an installed package is found without it)."""
    env = dict(os.environ if base is None else base)
    loaded = Path(__file__).resolve().parents[1]
    source = root / "src" if carries(root) else loaded if loaded.name == "src" else None
    if source is not None:
        env["PYTHONPATH"] = os.pathsep.join(each for each in (str(source), env.get("PYTHONPATH", "")) if each)
    return env
