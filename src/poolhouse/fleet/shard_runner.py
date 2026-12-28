"""The environment received tests run in: Poolhouse's own, holding the test runner and nothing the run has to be trusted with.

It is a virtual environment under this device's state, one for each content of the hashed lock, filled with this package's base
libraries and the ``test-runner`` extra at the locked digests. It is never the installation's runtime, whose files are verified, and
never a checkout's ``.venv``, which anyone who writes the checkout could put code in. `build_or_say`
builds it, as a process of its own so that cancelling a shard or running out of its time ends the install with it.
"""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import subprocess
import sys
import venv
from pathlib import Path

from poolhouse import home, lock, pinned, provision
from poolhouse.log import say

from . import shard_box

EXTRA = "test-runner"
READY = "ready"
"""The file that says an environment is whole."""
PACKAGES = Path(__file__).resolve().parents[2]
"""The folder this package is imported from, which a run of a tree that does not hold the package needs on its path."""


def releases() -> list:
    """The locked releases an environment holds."""
    asked = [*provision.requirements(""), *provision.requirements(EXTRA)]
    return [one for one in pinned.select(asked) if one.applies()]


def folder() -> Path:
    """Where the environment for this lock and this Python is, built or not."""
    key = hashlib.sha256(pinned.FILE.read_bytes() + f"{sys.version_info[0]}.{sys.version_info[1]}".encode()).hexdigest()[:16]
    return home.state("shard-runner", key)


def interpreter(environment: Path | None = None) -> Path:
    environment = environment or folder()
    return environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def ready() -> bool:
    built = folder()
    return (built / READY).is_file() and interpreter(built).is_file()


def refusal() -> str:
    """Why this device cannot run a received test, or an empty string: what `shard_caps` says before anything is sent."""
    if shard_box.needs_fence() and not shard_box.boxes():
        return (f"this Mac takes a received test only inside the fence of test runs, and the fence cannot be applied here: "
                f"{shard_box.SANDBOX_EXEC} and the installed {shard_box.FENCE} are both needed")
    if ready():
        return ""
    try:
        releases()
    except (provision.Unavailable, pinned.Unpinned) as exc:
        return f"the test runner cannot be installed here: {exc}"
    if missing := [name for name in ("venv", "ensurepip") if importlib.util.find_spec(name) is None]:
        return f"the test runner cannot be installed here: {sys.executable} has no {' or '.join(missing)}"
    if held := provision.download_refusal():
        return f"the test runner is not installed here and {held}"
    return ""


def build() -> None:
    """Make the environment, or nothing where it is whole. Raises `provision.Unavailable`."""
    if ready():
        return
    built = folder()
    built.parent.mkdir(parents=True, exist_ok=True)
    with lock.only_one(built.parent / "install.lock", wait=True, timeout=provision.WAIT_S, note="installing the test runner"):
        if ready():
            return
        shutil.rmtree(built, ignore_errors=True)   # what a cancelled install left
        venv.create(built, with_pip=True, symlinks=sys.platform != "win32")
        provision.install(EXTRA, interpreter(built), releases())
        (built / READY).write_text("ready\n", encoding="utf-8")


COMMAND = f"from {__name__} import build_or_say; raise SystemExit(build_or_say())"
"""What `python -c` runs to build the environment in a process of its own."""


def build_or_say() -> int:
    """`build`, saying why when it cannot: the exit status of the process that runs it."""
    try:
        build()
    except (provision.Unavailable, pinned.Unpinned, OSError, subprocess.SubprocessError) as exc:
        say(f"the test runner could not be installed: {exc}")
        return 70
    return 0

