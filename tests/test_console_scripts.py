"""Every `[project.scripts]` target imports and answers `--help`, run in a process with an empty home and state root.

Nothing is skipped: a command whose import or help fails fails here, by name. A command that needs a library installs it the first
time it runs (`poolhouse.provision`), so a missing optional library is not a reason to leave one out.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS: dict[str, str] = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
RUN = (
    "import importlib, sys\n"
    "module, _, attr = sys.argv[1].partition(':')\n"
    "entry = getattr(importlib.import_module(module), attr)\n"
    "sys.argv = [sys.argv[2], '--help']\n"
    "sys.exit(entry())\n"
)


def resolved(target: str):
    module, _, attr = target.partition(":")
    return getattr(importlib.import_module(module), attr)


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_target_imports_and_is_callable(name: str) -> None:
    assert callable(resolved(SCRIPTS[name])), f"{name} = {SCRIPTS[name]}"


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_the_command_answers_help_in_isolated_state(name: str, tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
           "POOLHOUSE_HOME": str(tmp_path / "state"), "PYTHONPATH": os.pathsep.join([str(REPO / "src"), *sys.path])}
    (tmp_path / "home").mkdir()
    done = subprocess.run([sys.executable, "-c", RUN, SCRIPTS[name], name], cwd=tmp_path, env=env, capture_output=True, text=True,
                          timeout=120, check=False)
    assert done.returncode == 0, f"{name} --help exited {done.returncode}: {done.stderr[-400:]}"
    assert done.stdout.strip(), f"{name} --help printed nothing"
    assert not (tmp_path / "state").exists() or not list((tmp_path / "state").iterdir()), "--help wrote state"
