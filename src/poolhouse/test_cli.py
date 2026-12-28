"""``poolhouse test``: the one way to run a checkout's tests (`USAGE` says each word).

The runner is the checkout's own, ``scripts/testrun.py`` of the folder the command is run in or of one above it, run over that checkout's
``src`` by a Python that has pytest. ``init``, ``check``, ``list`` and ``devices`` need no runner.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

import poolhouse
from poolhouse import installed, platform, provision, testentry
from poolhouse.command import Group, flag, option
from poolhouse.log import warn
from poolhouse.testfarm import cli as project_cli, devices

__all__ = ["FOREGROUND", "JOB_COMMANDS", "USAGE", "checkout", "parser", "run"]

USAGE = """Run a checkout's tests.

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
"""

MOVED = "POOLHOUSE_TEST_MOVED"
"""Set for the process this command starts to run a checkout's runner, which removes it: that process is never moved again."""
NO_CHECKOUT = 4
project_cli.COMMANDS.add("devices", devices.run, help="the pool's devices and whether each takes tests",
                         options=(option("json"), flag("device", nargs="?", default="all")))
NO_RUNNER = tuple(each.name for each in project_cli.COMMANDS.commands)
"""The words that need no runner in the project."""
FOREGROUND = ("quick", "fast", "full", "slow", "all", "gate")
JOB_COMMANDS = ("submit", "status", "wait", "result", "stop", "subscribe", "_job")


def checkout(start: Path) -> Path | None:
    """The folder ``start`` or the nearest one above it that carries a test runner."""
    return next((folder for folder in (start, *start.parents) if (folder / testentry.RUNNER).is_file()), None)


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    kept, sys.dont_write_bytecode = sys.dont_write_bytecode, True   # a run leaves its checkout as it found it
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = kept
    return module


def _in_process(root: Path, argv: list[str]) -> int:
    """Run the runner of ``root`` in this process, as the program it was started as, saying first what its environment lacks."""
    sys.argv = [str(root / testentry.RUNNER), *argv]
    sys.path.insert(0, str(root / testentry.RUNNER.parent))
    if (root / testentry.RUNNER.parent / "envcheck.py").is_file():   # the standard library alone: it speaks before the runner imports pytest
        check = _load(root / testentry.RUNNER.parent / "envcheck.py", "envcheck")
        purposes = ["dev", "gate"] if argv[:1] == ["gate"] else ["dev"]
        status, text = check.report(purposes)
        if status and testentry.carries(root):
            _supply(check.extra_requirements("test", root))
            status, text = check.report(purposes)
        if status:
            raise SystemExit(text)
    if testentry.carries(root):
        _supply_engine()
    return _load(root / testentry.RUNNER, "testrun").main(argv)


def _supply_engine() -> None:
    """Where MLX is, the tests of its engine load that engine in this environment, where pytest installs nothing: what of it is missing is
    installed first, as `serve.mlx_tree` does before it starts a server here. What cannot be is warned about and those tests then fail."""
    if importlib.util.find_spec("mlx"):
        try:
            provision.ensure("spec", "mlx_lm", "mlx_vlm")
        except provision.Unavailable as why:
            warn(f"poolhouse test: {why}")


def _supply(wanted: list[str]) -> None:
    """Install, as at first use, each library of a full install (`installed.STANDARD`) that the test requirements ``wanted`` name and this
    interpreter lacks. What cannot be installed is warned about with why, and the preflight then reports it."""
    named = _names(wanted)
    for capability in installed.missing():
        if named & _names(provision.requirements(capability.extra)):
            try:
                provision.ensure(capability.extra, capability.module)
            except provision.Unavailable as why:
                warn(f"poolhouse test: {why}")


def _names(requirements: list[str]) -> set[str]:
    return {canonicalize_name(Requirement(line).name) for line in requirements}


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
    own = not testentry.carries(root) or Path(poolhouse.__file__).resolve().is_relative_to((root / "src").resolve())
    return python == sys.executable and own


def _move(root: Path, python: str, finder: ModuleType | None, argv: list[str]) -> int:
    """Run the command again under ``python`` over the checkout's source, and end with its status."""
    base = finder.environment() if finder and python != sys.executable else os.environ
    env = {**testentry.environment(root, base), MOVED: "1"}
    line = testentry.command(*argv, python=python)
    return _replace(line, env)


def _replace(line: list[str], env: Mapping[str, str]) -> int:
    """Go on as the command ``line``, one word an argument and no shell: on POSIX this process becomes it, so signals reach it; on Windows,
    which cannot, it is waited for and its status returned."""
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "posix":
        os.execve(line[0], line, dict(env))  # noqa: S606
    with platform.start_grouped(line, env=dict(env)) as child:
        while True:   # a console's Ctrl+C reaches the child too, which cancels its job: it is waited for, never ended here
            try:
                return child.wait()
            except KeyboardInterrupt:
                continue


def parser(base: str = "") -> argparse.ArgumentParser:
    """The words and options of a run, which the command and the checkout's runner both read; ``base`` is what ``quick``
    diffs against."""
    return Group("poolhouse test", USAGE, formatter_class=argparse.RawDescriptionHelpFormatter, options=(
        flag("tier", choices=[*FOREGROUND, "heavy", "ratchet", *JOB_COMMANDS]),
        flag("--update", action="store_true", help="ratchet: record a lower time"),
        flag("--allow-increase", action="store_true",
                            help="ratchet --update: record a higher time (refused for an agent)"),
        flag("--over", type=float, default=12.0, help="heavy: seconds per module"),
        flag("-n", "--workers", type=int, default=0,
                            help="xdist worker ceiling (default: 0 = automatic pool up to what the broker grants); -n 1 runs sequentially"),
        flag("--background", action="store_true",
                            help="admit this run as background: interactive runs go first and it runs at lower CPU priority"),
        flag("--no-reuse", action="store_true",
                            help="execute every named test file again, stored pass or not; only for watching a mutated test fail"),
        flag("--timeout", type=float, default=3600.0, help="wait: seconds to wait"),
        flag("--task", default="", help="submit/tier runs: the task whose watchers hear how the job ends; subscribe: the task to follow"),
        flag("--base", default=base, help="branch quick diffs against"),
        flag("--slow", action="store_true", help="quick: include slow tests"),
        flag("--full", action="store_true", help="gate: run every check even when the diff reaches none"),
        flag("--explain", action="store_true", help="quick: say what it would run and why, and run nothing"),
        flag("--on", default="", help="run the tier on this pool device (a name or fingerprint), or `all` of them"),
        flag("--split", action="store_true", help="--on: divide the test files between this machine and the devices"),
        flag("--artifact-output", action="store_true", help="macOS with --confine: keep test output in private inert artifacts"),
        flag("--confine", action="store_true", help="macOS: run pytest under the Seatbelt confinement kernel"),
    )).parser()


def run(argv: list[str] | None = None) -> int:
    """Run ``poolhouse test ARGV``."""
    argv = list(sys.argv[1:] if argv is None else argv)
    moved = os.environ.pop(MOVED, None)
    if client := os.environ.get(testentry.BOX):
        # In a coding box, which cannot nest a sandbox, bind a port or reach a node: the launcher runs this same command outside it, on a
        # copy of the working copy, and this prints what it printed and exits with its status (poolhouse.isolation.test_run).
        words = json.loads(client)
        return _replace([*words, "poolhouse", "test", *argv], os.environ)   # the launcher wrote the command
    if argv[:1] and argv[0] in NO_RUNNER:
        return project_cli.COMMANDS.run(argv)
    parser().parse_known_args(argv or ["--help"])   # --help and a word that is none are answered here, with no checkout
    root = checkout(Path.cwd().resolve())
    if root is None:
        warn(f"poolhouse test: no {testentry.RUNNER.as_posix()} in {Path.cwd()} or above it, so there are no tests to run here")
        return NO_CHECKOUT
    if moved:
        return _in_process(root, argv)
    finder = _finder(root)
    python = _interpreter(finder)
    return _in_process(root, argv) if _ready(root, python) else _move(root, python, finder, argv)
