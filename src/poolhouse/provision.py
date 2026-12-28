"""What Poolhouse can install, it installs the first time something needs it.

`module` and `ensure` put the requirements of one of this project's extras into the environment this
process runs in (a runtime Poolhouse made, or the project's virtual environment) with the installer a
runtime is built with (`net.uvinstall`, else pip through `net.packages`): from the package cache
alone first, so what was installed once installs again offline, then from the package index. The
requirements are the ones the project declares, never a name taken from input, and only the releases the
project's hashed lock lists are installed (`poolhouse.pinned`): a file that does not match its digest
fails the install, and what the lock does not hold is not installed. What is already installed is left
as it is unless something new needs another version of it. One process installs at a time; what is
here and not being written is used meanwhile. A system Python is never written to, and nothing is
installed when Poolhouse is upgraded: only when something needs it.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from importlib.metadata import PackageNotFoundError, packages_distributions, requires, version
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from poolhouse import lazy, lock, native_libs, safelaunch
from poolhouse.log import warn
from poolhouse.scopedflag import ScopedFlag

if TYPE_CHECKING:
    from packaging.requirements import Requirement

__all__ = ["SWITCH", "Unavailable", "download_refusal", "ensure", "install", "module", "nothing_installed", "refusal",
           "requirements", "target"]

SWITCH = "POOLHOUSE_INSTALL_AT_NEED"
"""``off`` stops every first-use install and download; nothing turns one on that is not otherwise allowed."""
LOCK = ".poolhouse-install.lock"
WRITING = ".writing"
"""Beside the lock, the distributions the install holding it is writing."""
WAIT_S = 1800.0
INSTALL_S = 1800.0
BEAT_S = 15.0
"""Seconds between the lines saying an install is still running."""
ROUNDS = 5
"""How many times an install is asked again for what the newly installed releases turn out to need."""

Installer = Callable[[Path, Path], subprocess.CompletedProcess]
"""``(interpreter, requirements file) -> result``: what installs locked releases."""

_LOOKING = ScopedFlag("poolhouse.provision.looking")
nothing_installed = _LOOKING.held
"""``with nothing_installed():`` inside, nothing is installed or downloaded and what is missing is reported as missing:
for a status check, and for what the product tries on its own that nobody asked for."""


def _requirement(text: str) -> Requirement:
    """A requirement read with `packaging`, imported only here and in `canonicalize_name`: asking whether anything may be
    downloaded (`download_refusal`) works on a Python that has no third-party package, as `app/android/build.py` runs."""
    return lazy.load("packaging.requirements", "Requirement")(text)


def canonicalize_name(name: str) -> str:
    return lazy.load("packaging.utils", "canonicalize_name")(name)


class Unavailable(ModuleNotFoundError):
    """A module missing here that could not be installed; the message says why and ``name`` names it."""


def _held_back() -> str:
    """Why nothing may be installed at all right now: the switch, or a caller that only looks."""
    if os.environ.get(SWITCH, "").strip().lower() == "off":
        return f"installing at first use is switched off ({SWITCH}=off)"
    return "this check installs and downloads nothing" if _LOOKING.is_set() else ""


def download_refusal() -> str:
    """Why nothing may be fetched from the internet at first use, or an empty string when it may."""
    if refused := _held_back():
        return refused
    saved = lazy.load("poolhouse.fleet.runtime_paths", "settings_root")() / "settings.json"
    if saved.is_file() and lazy.load("poolhouse.fleet.settings", "Settings").load(saved).download_sources == "lan":
        return "this device's download source is LAN only (Settings, Downloads), so nothing is fetched from the internet"
    return ""


def refusal() -> str:
    """Why a missing extra could not be installed here, known without trying; empty when it would be tried."""
    if refused := _held_back():
        return refused
    try:
        target()
    except Unavailable as exc:
        return str(exc)
    return ""


def target() -> Path:
    """The interpreter whose environment may be installed into. Raises `Unavailable` for one that may not."""
    if getattr(sys, "frozen", False):
        raise Unavailable("this is the packaged app, whose libraries ship inside it; libraries for jobs are "
                          "installed into its own environment instead")
    if sys.prefix == sys.base_prefix:
        raise Unavailable(f"{sys.executable} is a system Python and Poolhouse installs no system packages; run this "
                          "from Poolhouse's own runtime or the project's virtual environment")
    return Path(sys.executable)


def _table() -> dict[str, list[str]]:
    """Every extra's declared requirements, and the base ones under ``""``: the source checkout's own
    ``pyproject.toml``, else the installed distribution's metadata."""
    checkout = lazy.load("poolhouse.paths", "source_checkout")()
    if checkout is not None:
        project = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        return {"": list(project.get("dependencies", [])), **project.get("optional-dependencies", {})}
    try:
        base = [line for line in requires("poolhouse") or [] if "extra ==" not in line]
        return {"": base, **lazy.load("poolhouse.installed", "declared")()}
    except PackageNotFoundError as exc:
        raise Unavailable("this copy of Poolhouse records no requirements: it is neither a source checkout "
                          "nor an installed distribution") from exc


def requirements(extra: str, table: dict[str, list[str]] | None = None) -> list[str]:
    """What installing ``extra`` asks for on this interpreter, the extras it names inside ``poolhouse[...]``
    followed. ``poolhouse`` itself is never among them: it is not installed from an index."""
    table = _table() if table is None else table
    out: list[str] = []
    seen: set[str] = set()
    waiting = [extra]
    while waiting:
        name = waiting.pop(0)
        if name in seen:
            continue
        seen.add(name)
        if name not in table:
            raise Unavailable(f"this Poolhouse declares no {name!r} extra")
        for text in table[name]:
            want = _requirement(text)
            if want.marker is not None and not want.marker.evaluate({"extra": name}):
                continue
            if canonicalize_name(want.name) == "poolhouse":
                waiting.extend(sorted(want.extras))
                continue
            want.marker = None
            if str(want) not in out:
                out.append(str(want))
    return out


def _holds(want: Requirement) -> bool:
    """Whether a version of ``want`` that satisfies it is installed in this environment."""
    try:
        here = version(want.name)
    except PackageNotFoundError:
        return False
    return want.specifier.contains(here, prereleases=True)


def _unmet(names: list[str]) -> list[Requirement]:
    """What the installed distributions ``names`` depend on that is not installed in a version they accept."""
    out = []
    for name in names:
        try:
            declared = requires(name) or []
        except PackageNotFoundError:
            continue
        for want in map(_requirement, declared):
            if (want.marker is None or want.marker.evaluate({"extra": ""})) and not _holds(want):
                out.append(want)
    return out


def _lock(python: Path | None) -> Path:
    """The lock beside the environment being installed into: this one's, else ``python``'s (``<prefix>/bin/python``)."""
    return (Path(sys.prefix) if python is None else python.parent.parent) / LOCK


def _present(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False
    except ValueError:
        return name in sys.modules


@contextmanager
def _beating(what: str) -> Iterator[None]:
    """Say every `BEAT_S` seconds that ``what`` is still running."""
    done = threading.Event()
    began = time.monotonic()

    def beat() -> None:
        while not done.wait(BEAT_S):
            warn(f"still {what} ({time.monotonic() - began:.0f}s)")

    thread = threading.Thread(target=beat, daemon=True, name="install-progress")
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def _install(python: Path, locked: Path) -> subprocess.CompletedProcess:
    """Install the releases ``locked`` lists, and nothing else, into ``python``'s environment, each file held to its digest:
    from the package cache alone first, then from the index."""
    uv = lazy.load("poolhouse.net.uvinstall", "install")
    environment = lazy.load("poolhouse.runtime", "installer_environment")()
    cached = uv(python, locked, timeout=INSTALL_S, environment=environment, offline=True)
    if cached is not None and not cached.returncode:
        return cached
    if refused := download_refusal():
        raise Unavailable(f"they are not in this device's package cache, and {refused}")
    if cached is not None:
        return uv(python, locked, timeout=INSTALL_S, environment=environment)
    if not _present("pip"):
        with safelaunch.empty_directory() as nowhere:
            subprocess.run([safelaunch.absolute(python), "-I", "-m", "ensurepip"], capture_output=True, timeout=INSTALL_S,
                           check=False, env=environment, cwd=nowhere)
    return lazy.load("poolhouse.net.packages", "run")(python, ["install"], timeout=INSTALL_S, env=environment, locked=locked)


def _being_written(held: Path, modules: tuple[str, ...]) -> bool:
    """Whether the install holding the lock ``held`` is writing a distribution one of ``modules`` comes from; one whose
    distribution cannot be named is taken to be."""
    if all(sys.modules.get(name) is not None for name in modules) or not (held.is_file() and lock.held_by(held)):
        return False
    try:
        writing = set(held.with_name(held.name + WRITING).read_text(encoding="utf-8").split())
    except OSError:
        return False   # whoever holds it has written nothing yet
    owners = packages_distributions() if writing else {}
    return any(not (names := owners.get(module.partition(".")[0])) or writing & set(map(canonicalize_name, names))
               for module in modules if writing)


def _supply(extra: str, wanted: tuple[str, ...], python: Path | None,
            run: Installer | None) -> None:
    if refused := _held_back():
        raise Unavailable(f"the {extra!r} libraries ({', '.join(wanted)}) are not ready here, and {refused}")
    held = _lock(python)
    writing = held.with_name(held.name + WRITING)
    python = python or target()
    try:
        with lock.only_one(held, wait=True, timeout=WAIT_S, announce=warn, note=f"installing the {extra} libraries"):
            writing.unlink(missing_ok=True)   # what a process that died left behind
            try:
                _install_missing(extra, wanted, python, partial(_noted, writing, run or _install))
            finally:
                writing.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        raise Unavailable(f"the {extra!r} libraries could not be installed: {exc}") from exc


def _install_missing(extra: str, wanted: tuple[str, ...], python: Path,
                     run: Installer) -> None:
    """Under the lock: install the extra unless what was wanted arrived while this process waited."""
    importlib.invalidate_caches()
    if all(map(_present, wanted)):
        return
    asked = requirements(extra)
    if not asked:
        raise Unavailable(f"the {extra!r} libraries have no release for this Python and system")
    pinned = lazy.load("poolhouse.pinned", "select")
    chosen = [one for one in pinned(asked) if one.applies()]
    ranges = {canonicalize_name(want.name): want for want in map(_requirement, asked)}
    needed = [one for one in chosen if not _holds(ranges.get(one.name) or _requirement(one.name))]
    warn(f"installing the {extra} libraries, needed for the first time: {', '.join(asked)}")
    for _ in range(ROUNDS):
        if not needed:
            break
        _put(extra, python, needed, run)
        importlib.invalidate_caches()
        short = {canonicalize_name(want.name) for want in _unmet([one.name for one in needed])}
        needed = [one for one in chosen if one.name in short]
    if needed or (gone := [name for name in wanted if not _present(name)]):
        raise Unavailable(f"installing the {extra!r} libraries did not bring "
                          f"{', '.join(one.name for one in needed) if needed else ', '.join(gone)}")
    warn(f"installed the {extra} libraries")


def _noted(writing: Path, run: Installer, python: Path, locked: Path) -> subprocess.CompletedProcess:
    """``run``, with the distributions ``locked`` lists recorded in ``writing`` first, so that a process needing another
    library does not wait for this install."""
    names = (line.partition("==")[0] for line in locked.read_text(encoding="utf-8").splitlines() if line[:1].isalnum())
    writing.write_text("\n".join(map(canonicalize_name, names)), encoding="utf-8")
    return run(python, locked)


def _put(extra: str, python: Path, needed: list, run: Installer) -> None:
    """Install the locked releases ``needed``, at their digests."""
    with tempfile.TemporaryDirectory(prefix="poolhouse-locked-") as scratch:
        locked = Path(scratch) / "requirements.txt"
        locked.write_text(lazy.load("poolhouse.pinned", "text")(needed), encoding="utf-8")
        with _beating(f"installing the {extra} libraries"):
            done = run(python, locked)
    if done.returncode:
        said = "\n".join(f"{done.stdout or ''}\n{done.stderr or ''}".strip().splitlines()[-12:])
        raise Unavailable(f"the {extra!r} libraries could not be installed (the installer exited "
                          f"{done.returncode}):\n{said}")


def install(what: str, python: Path, releases: list) -> None:
    """Install the locked ``releases`` into the environment of ``python``, one Poolhouse made for them. Raises `Unavailable`, a refused
    package source included."""
    if refused := _held_back():
        raise Unavailable(f"the {what!r} libraries are not ready here, and {refused}")
    try:
        _put(what, python, releases, _install)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        raise Unavailable(f"the {what!r} libraries could not be installed: {exc}") from exc


def ensure(extra: str, *modules: str, python: Path | None = None,
           run: Installer | None = None) -> None:
    """Have ``modules`` importable here, installing the extra ``extra`` when one is missing.

    ``python`` and ``run`` replace the interpreter written to and the installer. Raises `Unavailable`.
    """
    if all(map(_present, modules)) and not _being_written(_lock(python), modules):
        return
    try:
        _supply(extra, modules, python, run)
    except Unavailable as exc:
        exc.name = next((name for name in modules if not _present(name)), modules[0])
        raise


def module(name: str, extra: str) -> ModuleType:
    """The module ``name``, the extra ``extra`` installed first when it is not here. Raises `Unavailable`.

    On Windows, DLLs its wheel imports and does not carry (OpenSSL 3 for ladybug) are made loadable first (`native_libs`)."""
    try:
        native_libs.prepare(name)
    except OSError as exc:  # the import below then fails with the loader's own words about the DLL
        warn(f"{name}: its Windows libraries could not be put in place ({exc})")
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        missing = exc.name or name
    try:
        _supply(extra, tuple(dict.fromkeys((missing, name))), None, None)
    except Unavailable as exc:
        exc.name = missing
        raise
    return importlib.import_module(name)
