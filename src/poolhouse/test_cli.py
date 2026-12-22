"""``poolhouse test``: the one way to run a checkout's tests.

    poolhouse test quick     only the tests a change reaches; the full suite is CI's
    poolhouse test fast      every test not marked slow, gate or heavy
    poolhouse test full      every test not marked slow or gate (the whole-tree scans run in `gate`)
    poolhouse test slow      only the tests marked slow
    poolhouse test all       everything, slow included: what CI runs
    poolhouse test gate      the structural checks a merge is gated on (budgets, red-team coverage,
                             command reference, layers, human floors, the net scan, the switch table): a minute or two
    poolhouse test ratchet   compare the last full run's wall and CPU time with tests/full-tier-time.json
    poolhouse test TIER --background   admit the run as background (full, slow, a bare all/fast and
                             --redteam runs already are): interactive runs are admitted first
    poolhouse test heavy     rewrite tests/heavy-modules.txt from the recorded test durations
    poolhouse test submit TIER [PATH...]   start the same run in the background and print its job id
    poolhouse test status [JOB] | wait JOB [--timeout S] | result JOB | stop JOB
    poolhouse test TIER [FILE...] --on DEVICE|all [--split]   the same tier on other devices of the pool (docs/test-farm.md)
    poolhouse test devices [DEVICE] [--json]   the pool's other devices, whether each takes tests, and their last result here
    poolhouse test init|check|list [--root DIR] [SELECTOR...] [--json]   describe a project's tests in testfarm.toml, validate that
                             description and list its units (docs/test-execution.md)

A tier run is a background job that the command follows; Ctrl-C cancels it. A run that names test
files reuses an earlier pass of an unchanged file unless --no-reuse is given (docs/test-reuse.md).

Every pytest run is admitted by the shared host broker (scripts/testslots_runner.py, see
docs/test-execution.md): worker startup, collection and each test take CPU permits.

Arguments after the tier go to pytest.

The runner is the checkout's own, `scripts/testrun.py` of the folder the command is run in or of one above it, run over that checkout's
``src`` by a Python that has pytest. `init`, `check`, `list` and `devices` need no runner.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import poolhouse
from poolhouse.log import warn

__all__ = ["RUNNER", "checkout", "command", "environment", "main"]

RUNNER = Path("scripts") / "testrun.py"
"""Where a checkout keeps its test runner: a module with ``main(argv)``, started by this command and by nothing else."""
PROJECT_COMMANDS = ("init", "check", "list", "devices")
"""The commands the package answers itself, so they work on a project that has no runner."""
MOVED = "POOLHOUSE_TEST_MOVED"
"""Set for the process this command starts to run a checkout's runner, which removes it: that process is never moved again."""
NO_CHECKOUT = 4


def command(*words: str, python: str = "") -> list[str]:
    """The command line that runs ``poolhouse test WORDS`` under ``python`` (this interpreter); run it with `environment`."""
    return [python or sys.executable, "-P", "-m", "poolhouse.cli", "test", *words]


def _carries(root: Path) -> bool:
    """Whether the checkout ``root`` holds this package and command in its own ``src``."""
    return (root / "src" / "poolhouse" / "test_cli.py").is_file()


def environment(root: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """``base`` (this process's environment) with the package to run first on ``PYTHONPATH``: the ``src`` of the checkout ``root`` where
    it holds this command, else the source folder this process loaded it from (an installed package is found without it)."""
    env = dict(os.environ if base is None else base)
    loaded = Path(poolhouse.__file__).resolve().parent.parent
    source = root / "src" if _carries(root) else loaded if loaded.name == "src" else None
    if source is not None:
        env["PYTHONPATH"] = os.pathsep.join(each for each in (str(source), env.get("PYTHONPATH", "")) if each)
    return env


def checkout(start: Path) -> Path | None:
    """The folder ``start`` or the nearest one above it that carries a test runner."""
    return next((folder for folder in (start, *start.parents) if (folder / RUNNER).is_file()), None)


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _run(root: Path, argv: list[str]) -> int:
    """Run the runner of ``root`` in this process, as the program it was started as."""
    sys.argv = [str(root / RUNNER), *argv]
    return _load(root / RUNNER, "testrun").main(argv)


def _finder(root: Path) -> ModuleType | None:
    """The checkout's finder of a capable interpreter (`scripts/hooks/find_python.py`), or None where it has none."""
    path = root / "scripts" / "hooks" / "find_python.py"
    if not path.is_file():
        return None
    sys.path.append(str(path.parent))
    return _load(path, "poolhouse_test_find_python")


def _interpreter(finder: ModuleType | None) -> str:
    """An interpreter with pytest; this one when there is none, so the runner says what is missing."""
    found = finder.capable(("pytest",)) if finder else None
    return str(found) if found else sys.executable


def _ready(root: Path, python: str) -> bool:
    """Whether this process may run the runner itself: it is the interpreter chosen and it has loaded the checkout's own package."""
    own = not _carries(root) or Path(poolhouse.__file__).resolve().is_relative_to((root / "src").resolve())
    return python == sys.executable and own


def _move(root: Path, python: str, finder: ModuleType | None, argv: list[str]) -> int:
    """Run the command again under ``python`` over the checkout's source, and end with its status."""
    base = finder.environment() if finder and python != sys.executable else os.environ
    env = {**environment(root, base), MOVED: "1"}
    line = command(*argv, python=python)
    return _replace(line, env)


def _replace(line: list[str], env: Mapping[str, str]) -> int:
    """Go on as the command ``line``, one word an argument and no shell: on POSIX this process becomes it, so signals reach it; on Windows,
    which cannot, it is waited for and its status returned."""
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "posix":
        os.execve(line[0], line, dict(env))  # noqa: S606
    with subprocess.Popen(line, env=dict(env)) as child:
        while True:   # a console's Ctrl+C reaches the child too, which cancels its job: it is waited for, never ended here
            try:
                return child.wait()
            except KeyboardInterrupt:
                continue


def _project(argv: list[str]) -> int:
    """init, check, list (a project's testfarm.toml) and devices (the pool's devices that take tests)."""
    parser = argparse.ArgumentParser(prog="poolhouse test")
    parser.add_argument("tier", choices=PROJECT_COMMANDS)
    parser.add_argument("--root", default=".", help="init/check/list: the project directory")
    parser.add_argument("--json", action="store_true", help="list/devices: print JSON")
    args, rest = parser.parse_known_args(argv)
    args.select, args.device = rest, rest[0] if rest else "all"
    if args.tier == "devices":
        from poolhouse.testfarm import devices
        return devices.run(args)
    from poolhouse.testfarm import cli
    return {"init": cli.init, "check": cli.check, "list": cli.listing}[args.tier](args)


def main(argv: list[str] | None = None) -> int:
    """Run ``poolhouse test ARGV``."""
    argv = list(sys.argv[1:] if argv is None else argv)
    moved = os.environ.pop(MOVED, None)
    from poolhouse.isolation.environment import TESTS
    if client := os.environ.get(TESTS):
        # In a coding box, which cannot nest a sandbox, bind a port or reach a node: the launcher runs this same command outside it, on a
        # copy of the working copy, and this prints what it printed and exits with its status (poolhouse.isolation.test_run).
        words = json.loads(client)
        return _replace([*words, "poolhouse", "test", *argv], os.environ)   # the launcher wrote the command
    if argv[:1] in (["-h"], ["--help"]) or not argv:
        print(__doc__)
        return 0
    if argv[0] in PROJECT_COMMANDS:
        return _project(argv)
    root = checkout(Path.cwd().resolve())
    if root is None:
        warn(f"poolhouse test: no {RUNNER.as_posix()} in {Path.cwd()} or above it, so there are no tests to run here")
        return NO_CHECKOUT
    if moved:
        return _run(root, argv)
    finder = _finder(root)
    python = _interpreter(finder)
    return _run(root, argv) if _ready(root, python) else _move(root, python, finder, argv)
