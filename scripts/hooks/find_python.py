"""Run a script or a hook under a Python that has the package's dependencies, or say what it lacks.

A hook starts through its shebang and so does every script under `scripts/`, so the interpreter is whatever `python3` the PATH of the
session finds. On a machine where that is a newly installed Python with none of the dependencies (Homebrew's 3.14 in a shell with no
pyenv shims, a fresh Python on Windows) a hook that speaks to the board ended in `ModuleNotFoundError`, and so did
`scripts/lead-review`; `poolhouse test` printed an install line for the person to run. One finder serves both. `capable` is the first
interpreter that has the modules a caller names, taken in this order:

1. this interpreter, when it has them (nothing runs twice);
2. the project's own, because a source checkout is run, tested and reviewed with the dependencies and the test extras its developer
   installed for it, and the installed runtime has only what the library needs: the `.venv` or `venv` of the checkout (of the main
   checkout, for a linked worktree, which has none of its own), then the pyenv version `.python-version` names;
3. the interpreter of the installed runtime, the one `poolhouse.runtime.available()` verifies, asked of the runtime's own interpreter:
   a selection is kept per interpreter version (`runtime.identity()`), so from a Python of another version `available()` looks in a
   folder that holds nothing. Once verified, the answer is kept in the hook state until the selection or the interpreter changes.

`ensure` is for a hook: it runs the same script again under that interpreter, and with none says in one line what is lacking and ends
with status 0, because a hook never blocks. `rerun` is for a script: with none it returns, and the script fails with its own message.
Nothing is ever installed, and nothing outside Poolhouse's own state is written.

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

ROOT = Path(__file__).resolve().parent.parent.parent
"""The checkout this file belongs to: its own environments and `.python-version` name the project's interpreter."""
PROJECT = "POOLHOUSE_PROJECT"
"""Names the folder of another project to take the interpreter from, and none at all when empty (the tests set it; no launcher does)."""
REQUIRED = {"cryptography": "cryptography", "packaging": "packaging", "psutil": "psutil"}
"""The modules the board client imports from outside the standard library, each with the distribution `pyproject.toml` lists it as."""
if sys.platform == "win32":
    REQUIRED["win32api"] = "pywin32"
PROBE = "import sys; from poolhouse import runtime; chosen = runtime.available(); sys.stdout.write(str(chosen.python) if chosen else '')"
"""What the runtime's interpreter is asked: the interpreter of the runtime it verifies as selected, or nothing."""
HAS = "import importlib.util, sys; sys.exit(any(importlib.util.find_spec(name) is None for name in sys.argv[1:]))"
"""What a candidate interpreter is asked: whether it can import every module named on its command line."""
STAMP = "runtime-python.json"
FOREIGN = {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"}
"""What names another Python's modules or interpreter, and so is taken out of the environment of a run under another interpreter."""
AGAIN = "POOLHOUSE_PYTHON_RERUN"
"""Set for the run under another interpreter, and removed there at once: a run that was moved is never moved again."""
LAYOUTS = ("bin/python", "bin/python3", "Scripts/python.exe", "python.exe")
"""Where an interpreter lies under the prefix of a virtual environment or of a pyenv version, on each platform."""
VERIFY_S = 30


def missing(needs: tuple[str, ...] = ()) -> list[str]:
    """The modules of `REQUIRED`, and of ``needs`` beside them, that this interpreter cannot import."""
    lacking = []
    for module in (*REQUIRED, *needs):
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


def interpreter(prefix: Path) -> Path | None:
    """The interpreter under the prefix of a virtual environment or a pyenv version (`poolhouse.runtime.Runtime.python`), if there is one."""
    return next((path for path in (prefix / layout for layout in LAYOUTS) if path.is_file()), None)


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
    return python if python is not None and prefix.is_relative_to(runtimes().resolve()) else None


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


def main_checkout(root: Path) -> Path | None:
    """The checkout a linked worktree at ``root`` belongs to, which holds the environments the worktree has none of; None for any other."""
    if not (root / ".git").exists():
        return None
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True,
                              text=True, timeout=VERIFY_S, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    common = Path(done.stdout.strip()) if done.returncode == 0 and done.stdout.strip() else None
    return common.parent if common is not None and common.name == ".git" and common.parent != root else None


def pyenv_versions(root: Path) -> list[Path]:
    """The pyenv versions the checkout's `.python-version` names, each a prefix: a name that is a prefix of a version's (`3.13` for
    `3.13.5`) stands for the newest such version. Read from where pyenv keeps them, so a PATH with no pyenv shims is no obstacle."""
    try:
        names = (root / ".python-version").read_text(encoding="utf-8").split()
    except OSError:
        return []
    home = Path(os.environ.get("PYENV_ROOT") or Path.home() / ".pyenv")
    versions = home / "pyenv-win" / "versions" if os.name == "nt" else home / "versions"
    try:
        held = [each for each in versions.iterdir() if each.is_dir()]
    except OSError:
        return []
    found: list[Path] = []
    for name in names:
        matches = [each for each in held if each.name == name or each.name.startswith(name + ".")]
        found += sorted(matches, key=lambda each: [int(part) if part.isdigit() else 0 for part in each.name.split(".")], reverse=True)
    return found


def project_pythons() -> list[Path]:
    """The interpreters the project names, in the order they are tried: the checkout's `.venv` and `venv`, those of the main checkout
    when this one is a linked worktree, then the pyenv versions `.python-version` names."""
    named = os.environ.get(PROJECT)
    if named is not None and not named:
        return []
    root = Path(named) if named else ROOT
    homes = [root, *(each for each in (main_checkout(root),) if each is not None)]
    prefixes = [home / name for home in homes for name in (".venv", "venv")] + pyenv_versions(root)
    return [python for python in (interpreter(prefix) for prefix in prefixes) if python is not None]


def has(python: Path, modules: tuple[str, ...] | list[str]) -> bool:
    """Whether ``python``, asked on its own, can import every one of ``modules``."""
    try:
        return subprocess.run([str(python), "-I", "-c", HAS, *modules], capture_output=True, timeout=VERIFY_S, check=False,
                              env=environment(), stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def unavailable(lacking: list[str]) -> str:
    """Why nothing here can run what needs the modules in ``lacking``."""
    return (f"{sys.executable} has no {', '.join(lacking)}, the Python the project names ({ROOT}) has none to offer and no installed "
            f"Poolhouse runtime is selected under {runtimes()}")


def capable(needs: tuple[str, ...] = ()) -> Path | None:
    """The first interpreter that has the package's dependencies and the modules ``needs`` names: this one, the project's, then the
    installed runtime's; None when there is none."""
    wanted = [*REQUIRED, *needs]
    if not missing(needs):
        return Path(sys.executable)
    for python in project_pythons():
        if has(python, wanted):
            return python
    python = installed_python()
    return python if python is not None and (not needs or has(python, wanted)) else None


def run_again(python: Path) -> None:
    """Run this script again under ``python``, with the same arguments and the same input, and end with its status."""
    script = Path(sys.argv[0]).absolute()
    command = [str(python), str(script), *sys.argv[1:]]
    env = {**environment(), AGAIN: "1"}
    sys.stdout.flush()
    sys.stderr.flush()
    if os.name == "posix":
        os.execve(str(python), command, env)  # noqa: S606
    sys.exit(subprocess.run(command, env=env, check=False).returncode)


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


def rerun(needs: tuple[str, ...] = ()) -> bool:
    """Return True when this interpreter has the package's dependencies and the modules ``needs`` names. Otherwise run this script
    again under the first interpreter that has them (`capable`) and end with its status; with none, return False. Call it before the
    script imports any of them."""
    moved = os.environ.pop(AGAIN, None)
    if not missing(needs):
        return True
    python = None if moved else capable(needs)
    if python is not None and (sys.argv[0] and Path(sys.argv[0]).is_file()):
        run_again(python)
    return False


def ensure(stage: str, anyway: Callable[[], None] | None = None) -> None:
    """Return when this interpreter has the package's dependencies. Otherwise run this script again under the interpreter `capable`
    finds, with the same arguments and the same input, and end with its status; with none, say so and call ``anyway`` (the part of the
    hook that needs none of them), then end with status 0. Call it before the input is read."""
    if not rerun():
        give_up(stage, missing(), anyway)
