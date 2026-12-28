"""The environment received tests run in: Poolhouse's own, holding what the preflight of a test run asks for, built before any shard.

It is a virtual environment under this device's state (``shard-runner/<key>``, one for each content of the hashed lock, the requirements
and the Python version) with this package's base libraries and the project's ``test`` extra at the locked digests. It is never the
installation's runtime, whose files are verified, and never a checkout's ``.venv``, which anyone who writes the checkout could put code in.

The first time this device is asked whether it takes tests (`refusal`), one background process (`prepare`) builds it, and the answer says
that it is preparing. It says yes only once the preflight (``scripts/envcheck.py``, as `poolhouse test` runs it) has passed inside it. No
shard installs anything. An environment into or from which something was installed or removed since it passed is checked again, and built
again when it no longer passes. The content of its files is not checked: a program running as this user can change them unseen.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import math
import os
import secrets
import shutil
import subprocess
import sys
import time
import venv
from collections.abc import Iterator
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from poolhouse import files, home, lazy, lock, pinned, provision, safelaunch
from poolhouse.credentials import child_environment
from poolhouse.log import say

from . import shard_box

EXTRA = "test"
READY = "ready"
"""The file that says an environment passed the preflight; it holds the state the environment was in (`_state_of`)."""
INSTALLING = "install.lock"
PACKAGES = Path(__file__).resolve().parents[2]
"""The folder this package is imported from."""
SHIPPED = Path(__file__).resolve().parent / "_preflight"
"""Where the wheel keeps the preflight and the ``pyproject.toml`` it reads (``pyproject.toml``, ``force-include``)."""
CHECK_S = 120.0
RETRY_S, MOST_RETRY_S = 60.0, 3600.0
"""The wait before a failed or interrupted preparation is tried again: doubled after each try, up to the most."""
STARTING_S = 60.0
"""How long a started `prepare` may take to hold the lock before it counts as interrupted."""
MOST_REASON = 1200
PREFLIGHT = ("import sys; from pathlib import Path; project = Path(sys.argv[1]); sys.path.insert(0, str(project / 'scripts')); "
             "import envcheck; status, text = envcheck.report(['dev'], project); print(text); raise SystemExit(status)")
COMMAND = "import sys; sys.path.insert(0, sys.argv[1]); from poolhouse.fleet.shard_runner import prepare; raise SystemExit(prepare())"
"""What `python -c` runs, given `PACKAGES`, to prepare the environment in a process of its own."""
FAILURES = (provision.Unavailable, pinned.Unpinned, OSError, ValueError, RuntimeError, subprocess.SubprocessError)
"""What preparing may end with; a refused package source is a `ValueError`."""


class Unready(OSError):
    """There is no environment to run a test in."""


def releases() -> list:
    """The locked releases an environment holds. `pinned.Unpinned` or `provision.Unavailable`, naming what cannot be had here."""
    asked = [*provision.requirements(""), *provision.requirements(EXTRA)]
    chosen = [one for one in pinned.select(asked) if one.applies()]
    if missing := sorted({canonicalize_name(Requirement(text).name) for text in asked} - {one.name for one in chosen}):
        raise pinned.Unpinned(f"the lock holds no release of {', '.join(missing)} for this system, so it is not installed")
    return chosen


def root() -> Path:
    return home.state("shard-runner")


def folder() -> Path:
    """Where the environment for this lock, these requirements and this Python is, built or not."""
    asked = sorted([*provision.requirements(""), *provision.requirements(EXTRA)])
    held = pinned.FILE.read_bytes() + f"{asked}{sys.version_info[0]}.{sys.version_info[1]}".encode()
    return root() / hashlib.sha256(held).hexdigest()[:16]


def interpreter(environment: Path | None = None) -> Path:
    environment = environment or folder()
    return environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _site(environment: Path) -> Path:
    if sys.platform == "win32":
        return environment / "Lib" / "site-packages"
    return environment / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"


def _state_of(environment: Path) -> str:
    """What changes when something is installed into or removed from ``environment``; "" when the Python it was made from is gone or it is
    no environment."""
    try:
        settings = (environment / "pyvenv.cfg").read_text(encoding="utf-8").splitlines()
        made_from = {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in settings)}.get("home", "")
        if not made_from or not Path(made_from).is_dir():
            return ""
        return str(_site(environment).stat().st_mtime_ns)
    except (OSError, UnicodeError):
        return ""


def _mark(environment: Path) -> None:
    """Say that ``environment`` passed the preflight as it is now."""
    (_site(environment) / "__pycache__").mkdir(exist_ok=True)   # importing a lone module later then leaves the folder's own date alone
    (environment / READY).write_text(_state_of(environment), encoding="utf-8")


def ready() -> bool:
    """Whether the environment passed the preflight and nothing has been installed into or removed from it since."""
    built = folder()
    try:
        passed = (built / READY).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return bool(passed) and interpreter(built).is_file() and passed == _state_of(built)


def preflight_root() -> Path | None:
    """The folder with this installation's ``scripts/envcheck.py`` and ``pyproject.toml``: shipped in the wheel, else the source checkout."""
    return next((each for each in (SHIPPED, PACKAGES.parent)
                 if (each / "scripts" / "envcheck.py").is_file() and (each / "pyproject.toml").is_file()), None)


def check(environment: Path) -> str:
    """What the preflight of a test run finds missing in ``environment``; "" when it passes."""
    try:
        with safelaunch.empty_directory() as nowhere:
            done = subprocess.run([safelaunch.absolute(interpreter(environment)), "-B", "-I", "-c", PREFLIGHT, str(preflight_root())],
                                  cwd=nowhere, env=child_environment(), capture_output=True, text=True, errors="replace",
                                  timeout=CHECK_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the preflight did not run: {exc}"
    if not done.returncode:
        return ""
    return (done.stdout.strip() or done.stderr.strip() or f"it exited {done.returncode}").split("\nfix:")[0]


def _short(said: str) -> str:
    """``said`` on one line, its start and its end where it is long, in characters that any pipe the reason crosses takes."""
    text = " ".join(said.split()).encode("ascii", "replace").decode("ascii")
    return text if len(text) <= MOST_REASON else f"{text[:MOST_REASON // 3]} ... {text[-2 * MOST_REASON // 3:]}"


def _record() -> Path:
    """What became of the latest preparation of this environment; absent after one that passed."""
    return root() / f"{folder().name}.json"


def _noted() -> dict:
    try:
        found = json.loads(_record().read_text(encoding="utf-8"))
        return {"state": str(found["state"]), "attempts": max(1, int(found["attempts"])), "at": float(found["at"]),
                "reason": str(found["reason"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _note(state: str, attempts: int, reason: str = "") -> None:
    root().mkdir(parents=True, exist_ok=True)
    files.write_text(_record(), json.dumps({"version": 1, "state": state, "attempts": attempts, "at": time.time(), "reason": reason}))


def _start() -> None:
    """Start `prepare` in a process of its own, which outlives this one and holds none of its pipes."""
    root().mkdir(parents=True, exist_ok=True)
    launch = lazy.load("poolhouse.jobs", "launch")
    launch([sys.executable, "-B", "-P", "-c", COMMAND, str(PACKAGES)], log=root() / "prepare.log", env=child_environment(),
           hidden=True, cwd=root())


def _ask() -> str:
    """What `refusal` says of an environment that is not ready, starting its preparation unless one runs or the last ended too recently."""
    noted = _noted()
    preparing = ("preparing: this device is installing the test environment (the project's test extra, several gigabytes the first "
                 "time); ask again in a few minutes" + (f" (the last try: {noted['reason']})" if noted.get("reason") else ""))
    if lock.held_by(root() / INSTALLING):
        return preparing
    if noted:
        since = time.time() - noted["at"]
        if noted["state"] == "starting" and since < STARTING_S:
            return preparing
        if (again := min(RETRY_S * 2 ** min(noted["attempts"] - 1, 16), MOST_RETRY_S) - since) > 0:
            why = noted["reason"] if noted["state"] == "failed" else "the install was interrupted"
            return f"the test environment could not be prepared: {why}; it is tried again in {math.ceil(again / 60)} min"
    _note("starting", noted.get("attempts", 0) + 1, noted.get("reason", ""))
    _start()
    return preparing


def refusal() -> str:
    """Why this device cannot run a received test now, or an empty string: what `shard_caps` says before anything is sent. It is asked with
    the node's lock held, so it installs nothing and waits for nothing: `prepare` does the work in a process of its own."""
    if shard_box.needs_fence() and not shard_box.boxes():
        return (f"this Mac takes a received test only inside the fence of test runs, and the fence cannot be applied here: "
                f"{shard_box.SANDBOX_EXEC} and the installed {shard_box.FENCE} are both needed")
    try:
        releases()
    except (provision.Unavailable, pinned.Unpinned) as exc:
        return f"the test environment cannot be installed here: {exc}"
    if preflight_root() is None:
        return "the test environment cannot be checked here: this installation does not carry the preflight of test runs"
    if ready():
        if _stale():
            _start()   # which only removes them
        return ""
    if missing := [name for name in ("venv", "ensurepip") if importlib.util.find_spec(name) is None]:
        return f"the test environment cannot be installed here: {sys.executable} has no {' or '.join(missing)}"
    if not (folder() / READY).is_file() and (held := provision.download_refusal()):
        return f"the test environment is not installed here and {held}"
    return _ask()


def _prepare() -> None:
    built = folder()
    if (built / READY).is_file() and not check(built):   # something was installed into it or removed from it since it passed
        _mark(built)
        return
    if _in_use(built.name):
        raise Unready("a shard is running in it, so it is built again after that ends")
    chosen = releases()
    passed = False
    try:
        venv.create(built, clear=True, with_pip=True, symlinks=sys.platform != "win32")
        provision.install(EXTRA, interpreter(built), chosen)
        if missing := check(built):
            raise provision.Unavailable(f"the preflight of a test run does not pass in it: {missing}")
        passed = True
    finally:
        if not passed:
            shutil.rmtree(built, ignore_errors=True)
    _mark(built)


def prepare() -> int:
    """Build the environment, or check one that changed, then remove those of older locks: the process `refusal` starts, one at a time on
    this device. 70 when it could not be prepared, which `refusal` then says."""
    root().mkdir(parents=True, exist_ok=True)
    try:
        with lock.only_one(root() / INSTALLING, wait=False, note="preparing the test environment"):
            noted = _noted()
            if not ready():
                attempts = noted.get("attempts", 1)
                _note("installing", attempts, noted.get("reason", ""))
                try:
                    _prepare()
                except FAILURES as exc:
                    reason = _short(str(exc))
                    _note("failed", attempts, reason)
                    say(f"the test environment could not be prepared: {reason}")
                    return 70
            _record().unlink(missing_ok=True)
            prune()
    except lock.Busy:
        return 0
    return 0


def _in_use(key: str) -> bool:
    return any(lock.held_by(each) for each in (root() / "uses").glob(f"{key}.*.lock"))


@contextlib.contextmanager
def using() -> Iterator[None]:
    """Hold the environment for a run, so that it is not removed or built again under it. Raises `Unready` where there is none."""
    if not ready():
        raise Unready("the test environment is not ready on this device; it is prepared when the device is next asked whether it takes tests")
    held = root() / "uses" / f"{folder().name}.{os.getpid()}-{secrets.token_hex(4)}.lock"
    try:
        with lock.held(held):
            yield
    finally:
        with contextlib.suppress(OSError):
            held.unlink(missing_ok=True)


def _stale() -> list[Path]:
    """The environments of older locks that no run holds."""
    current = folder().name
    try:
        found = list(root().iterdir())
    except OSError:
        return []
    return [each for each in found if each.is_dir() and each.name not in (current, "uses") and not _in_use(each.name)]


def prune() -> None:
    """Remove the environments of older locks that no run holds. Called while `INSTALLING` is held."""
    for each in _stale():
        shutil.rmtree(each, ignore_errors=True)
        with contextlib.suppress(OSError):
            each.with_name(f"{each.name}.json").unlink(missing_ok=True)
    for left in (root() / "uses").glob("*.lock"):
        if not lock.held_by(left):
            with contextlib.suppress(OSError):
                left.unlink()
