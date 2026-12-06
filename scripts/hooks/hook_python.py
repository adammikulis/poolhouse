"""Run a hook under a Python that has the package's dependencies, or say in one line what it lacks and end without blocking.

The harness starts a hook through its shebang, so the interpreter is whatever `python3` the harness's PATH finds. On a machine whose
`python3` is a newly installed Python that is one with none of the dependencies, and a hook that speaks to the board ended in
`ModuleNotFoundError`: no subagent was registered and no milestone reached the lead. `ensure` returns when this interpreter has the
dependencies; otherwise it runs the same script again under the interpreter of the installed runtime and ends with that run's status.

The runtime is the one `poolhouse.runtime.available()` verifies, asked of the runtime's own interpreter: a selection is kept per
interpreter version (`runtime.identity()`), so from a Python of another version `available()` looks in a folder that holds nothing.
Once verified, the answer is kept in the hook state until the selection or the interpreter changes, so a hook pays for it once.
Nothing is ever installed, and the hook ends with status 0 when it cannot run: a hook never blocks.

The standard library alone is used, and nothing newer than the Python macOS ships, so a Python that cannot load the package can load this.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

REQUIRED = {"cryptography": "cryptography", "packaging": "packaging", "psutil": "psutil"}
"""The modules the board client imports from outside the standard library, each with the distribution `pyproject.toml` lists it as."""
if sys.platform == "win32":
    REQUIRED["win32api"] = "pywin32"
PROBE = "import sys; from poolhouse import runtime; chosen = runtime.available(); sys.stdout.write(str(chosen.python) if chosen else '')"
"""What the runtime's interpreter is asked: the interpreter of the runtime it verifies as selected, or nothing."""
STAMP = "runtime-python.json"
FOREIGN = {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"}
"""What names another Python's modules or interpreter, and so is taken out of the environment of a run under the runtime."""
VERIFY_S = 30


def missing() -> list[str]:
    """The modules of `REQUIRED` this interpreter cannot import."""
    lacking = []
    for module in REQUIRED:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            lacking.append(module)
    return lacking


def runtimes() -> Path:
    """The folder that holds a selected runtime for each interpreter version (`poolhouse.runtime.directory()` is one of them)."""
    named = os.environ.get("POOLHOUSE_HOME")
    return (Path(named).expanduser() if named else Path.home() / ".poolhouse") / "runtimes"


def interpreter(prefix: Path) -> Path:
    """The interpreter of a runtime's virtual environment (`poolhouse.runtime.Runtime.python`)."""
    return prefix / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def selections() -> list[Path]:
    """The selection files of this platform's runtimes, the newest interpreter version first."""
    mine = f"{sys.platform}-{platform.machine().lower()}-"
    try:
        folders = sorted((each for each in runtimes().iterdir() if each.name.startswith(mine)), reverse=True)
    except OSError:
        return []
    return [each / "selected.json" for each in folders if (each / "selected.json").is_file()]


def environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in FOREIGN}


def same(one: str | Path, other: str | Path) -> bool:
    try:
        return Path(one).samefile(other)
    except OSError:
        return False


def candidate(selection: Path) -> Path | None:
    """The interpreter a selection file names, when it lies in the runtimes folder; None for anything else."""
    try:
        prefix = Path(json.loads(selection.read_text(encoding="utf-8"))["prefix"]).resolve()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    python = interpreter(prefix)
    return python if prefix.is_relative_to(runtimes().resolve()) and python.is_file() else None


def verified(python: Path) -> bool:
    """Whether the runtime of ``python``, asked in its own interpreter, verifies as selected and names ``python`` as its own."""
    try:
        done = subprocess.run([str(python), "-I", "-c", PROBE], capture_output=True, text=True, timeout=VERIFY_S, check=False,
                              env=environment())
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and bool(done.stdout.strip()) and same(done.stdout.strip(), python)


def stamped(selection: Path, python: Path) -> list:
    """What a verification holds for: the selection and the interpreter, by where they are, their size and when they changed."""
    chosen, own = selection.stat(), python.stat()
    return [str(selection), chosen.st_mtime_ns, chosen.st_size, str(python), own.st_mtime_ns, own.st_size]


def remembered(stamp: list) -> bool:
    """Whether the runtime ``stamp`` describes was verified before and nothing about it has changed since."""
    try:
        import hook_state
        return json.loads((hook_state.state_dir() / STAMP).read_text(encoding="utf-8")) == stamp
    except (ImportError, OSError, ValueError):
        return False


def remember(stamp: list) -> None:
    with contextlib.suppress(ImportError, OSError):
        import hook_state
        (hook_state.state_dir() / STAMP).write_text(json.dumps(stamp), encoding="utf-8")


def installed_python() -> Path | None:
    """The interpreter of the installed runtime selected on this machine, whatever version of Python asks; None when there is none."""
    for selection in selections():
        python = candidate(selection)
        if python is None:
            continue
        try:
            stamp = stamped(selection, python)
        except OSError:
            continue
        if remembered(stamp):
            return python
        if verified(python):
            remember(stamp)
            return python
    return None


def unavailable(lacking: list[str]) -> str:
    """Why nothing here can run what needs the modules in ``lacking``."""
    return f"{sys.executable} has no {', '.join(lacking)} and no installed Poolhouse runtime is selected under {runtimes()}"


def capable() -> Path | None:
    """The interpreter that has the package's dependencies: this one, else the installed runtime's; None when there is neither."""
    return installed_python() if missing() else Path(sys.executable)


def give_up(stage: str, lacking: list[str], anyway: Callable[[], None] | None) -> None:
    """Tell, in one line on the error output and in the record the agent is told of, what this hook could not do and why; then do what
    needs none of the dependencies and end with status 0."""
    line = f"workspace {stage}: {unavailable(lacking)}, so the hook did nothing; `poolhouse runtime ensure` installs it"
    print(line, file=sys.stderr)
    with contextlib.suppress(ImportError, OSError):
        import hook_failures
        import hook_state
        hook_failures.record(hook_state.state_dir(), Path(sys.argv[0]).name, stage, line)
    if anyway is not None:
        anyway()
    sys.exit(0)


def ensure(stage: str, anyway: Callable[[], None] | None = None) -> None:
    """Return when this interpreter has the package's dependencies. Otherwise run this script again under the installed runtime's
    interpreter, with the same arguments and the same input, and end with its status; with no runtime to run it under, say so and call
    ``anyway`` (the part of the hook that needs none of them), then end with status 0. Call it before the input is read."""
    lacking = missing()
    if not lacking:
        return
    python = installed_python()
    script = Path(sys.argv[0]).absolute()
    if python is None or same(python, sys.executable) or not script.is_file():
        give_up(stage, lacking, anyway)
    sys.exit(subprocess.run([str(python), str(script), *sys.argv[1:]], env=environment(), check=False).returncode)
