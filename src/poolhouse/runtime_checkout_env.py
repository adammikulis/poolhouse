"""A source checkout's own environments (``.venv``, ``venv``) run the checkout's source, never a copy of Poolhouse.

A wheel installed there stays at the commit it was built from, so the checkout's interpreter runs old code. `repair`, which
`poolhouse runtime ensure` runs, writes what an editable install holds (a path file naming the checkout's ``src``, and the
metadata of the published commit's ``pyproject.toml``) and removes the copy. This process does all of it: nothing of the
checkout or of an environment is run, no build backend, interpreter or installer.

An environment is touched only while git tracks no file of it and every folder from it down to ``site-packages`` is a real
folder. Those folders are held open and every name is reached from them, so nothing is read, written or removed through a link.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import locale
import os
import re
import shutil
import stat
import subprocess
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from poolhouse import runtime, runtime_deploy, runtime_git
from poolhouse.isolation.environments import PYTHON
from poolhouse.lock import Busy, only_one
from poolhouse.private_path import redirected

__all__ = ["Repair", "repair", "stale"]

DIST_INFO = re.compile(r"(?i)poolhouse-([^-]+)\.dist-info")
EDITABLE_FILES = re.compile(r"(?i)_poolhouse\.pth|__editable__\.poolhouse-.*\.pth|__editable___poolhouse_.*finder\.py")
SCRIPT = re.compile(r"\.\./\.\./Scripts/[^/]+" if os.name == "nt" else r"\.\./\.\./\.\./bin/[^/]+")
"""Where a distribution's ``RECORD`` lists its commands, from ``site-packages``."""
LIMIT = 4 << 20


@dataclass(frozen=True, slots=True)
class Repair:
    """What became of one stale copy: whether it was replaced, and the line that says so or says why not."""

    ok: bool
    line: str


@dataclass(frozen=True, slots=True)
class _Folder:
    """A real folder. Where the system reaches names from an open folder, ``descriptor`` holds it open and is what is used."""

    path: Path
    descriptor: int | None

    def _at(self, name: str) -> tuple[str | Path, int | None]:
        """What to hand a call to reach ``name``: the name and the open folder, or where none is held the whole path."""
        return (self.path / name, None) if self.descriptor is None else (name, self.descriptor)

    def names(self) -> list[str]:
        with os.scandir(self.path if self.descriptor is None else self.descriptor) as found:
            return [each.name for each in found]

    def info(self, name: str) -> os.stat_result | None:
        target, within = self._at(name)
        try:
            return os.stat(target, dir_fd=within, follow_symlinks=False)
        except FileNotFoundError:
            return None

    @contextlib.contextmanager
    def folder(self, name: str) -> Iterator[_Folder]:
        """The real folder ``name``; `OSError` for a link, anything else, or nothing."""
        with _opened(self.path / name, *self._at(name)) as found:
            yield found

    def read(self, name: str) -> str:
        """The text of the plain file ``name``; empty for a link, anything else, or nothing."""
        info = self.info(name)
        if info is None or redirected(info) or not stat.S_ISREG(info.st_mode):
            return ""
        target, within = self._at(name)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(target, flags, dir_fd=within), "rb") as held:
            return held.read(LIMIT).decode("utf-8", errors="replace")

    def remove(self, name: str) -> None:
        """Take ``name`` away, a folder with what it holds; a link goes and what it names stays."""
        info = self.info(name)
        if info is None:
            return
        target, within = self._at(name)
        if stat.S_ISDIR(info.st_mode) and not redirected(info):
            shutil.rmtree(target, dir_fd=within)
            return
        try:
            os.unlink(target, dir_fd=within)
        except OSError:   # a Windows link to a folder is removed as a folder
            os.rmdir(target, dir_fd=within)

    def create(self, name: str, data: bytes) -> None:
        """Put a new plain file ``name`` holding ``data`` in place of whatever had the name."""
        self.remove(name)
        target, within = self._at(name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(target, flags, 0o644, dir_fd=within), "wb") as held:
            held.write(data)

    def make(self, name: str) -> None:
        target, within = self._at(name)
        os.mkdir(target, dir_fd=within)


@contextlib.contextmanager
def _opened(path: Path, target: str | Path, within: int | None) -> Iterator[_Folder]:
    info = os.stat(target, dir_fd=within, follow_symlinks=False)
    if redirected(info) or not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(f"{path} is a link or is not a folder")
    if os.name == "nt":
        yield _Folder(path, None)
        return
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=within)
    try:
        yield _Folder(path, descriptor)
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def _below(folder: _Folder, names: tuple[str, ...]) -> Iterator[_Folder]:
    """The folder ``names`` lead to from ``folder``, every one of them a real folder."""
    if not names:
        yield folder
        return
    with folder.folder(names[0]) as inner, _below(inner, names[1:]) as last:
        yield last


@contextlib.contextmanager
def _site_packages(environment: Path) -> Iterator[tuple[_Folder, str]]:
    """The ``site-packages`` the interpreter of ``environment`` writes and its Python version, found by reading ``pyvenv.cfg``.
    Raises `OSError` for what is not a virtual environment or has a link or no folder on the way."""
    with _opened(environment, environment, None) as top:
        said = re.search(r"(?m)^\s*version(?:_info)?\s*=\s*(\d+)\.(\d+)", top.read("pyvenv.cfg"))
        if said is None:
            raise FileNotFoundError(f"{environment} is not a virtual environment")
        with top.folder("Scripts" if os.name == "nt" else "bin"):
            pass
        version = f"{said[1]}.{said[2]}"
        names: tuple[str, ...] = ("Lib", "site-packages")
        if os.name != "nt":
            with top.folder("lib") as library:
                free = f"python{version}t"
                names = ("lib", free if library.info(free) is not None else f"python{version}", "site-packages")
        with _below(top, names) as site:
            yield site, version


def _copies(site: _Folder) -> tuple[list[str], str]:
    """The names of every Poolhouse ``dist-info`` in ``site``, and the version of the copy it holds, empty when it holds none.
    A copy is a distribution the installer did not record as editable (PEP 610), or a ``poolhouse`` package of its own."""
    held, copy = [], ""
    for name in site.names():
        found = DIST_INFO.fullmatch(name)
        if not found:
            continue
        held.append(name)
        said = ""
        info = site.info(name)
        if info is not None and stat.S_ISDIR(info.st_mode) and not redirected(info):
            with site.folder(name) as inside:
                said = inside.read("direct_url.json")
        try:
            editable = json.loads(said)["dir_info"]["editable"] is True
        except (ValueError, KeyError, TypeError):
            editable = False
        copy = copy if editable else found[1]
    package = site.info("poolhouse")
    if not copy and package is not None and stat.S_ISDIR(package.st_mode) and not redirected(package):
        with site.folder("poolhouse") as inside:
            copy = "of an unknown version" if inside.info("__init__.py") is not None else ""
    return held, copy


def stale(checkout: Path) -> list[Path]:
    """The environments of ``checkout`` that hold a copy of Poolhouse. Reads a few folders, writes and runs nothing; empty when
    ``checkout`` is not Poolhouse's source. An environment with a link on the way to its ``site-packages`` is not looked into."""
    if not (checkout / "src" / "poolhouse" / "__init__.py").is_file():
        return []
    found = []
    for environment in (checkout.resolve() / name for name in PYTHON):
        with contextlib.suppress(OSError), _site_packages(environment) as (site, _):
            if _copies(site)[1]:
                found.append(environment)
    return found


def repair(checkout: Path, commit: str, environments: list[Path]) -> list[Repair]:
    """Replace the copy in each of ``environments`` (from `stale`) with an editable install of ``checkout``, its metadata read
    from ``commit``, which the caller has admitted. A failure is returned with why, never raised; nothing is returned while
    another process is repairing."""
    done: list[Repair] = []
    try:
        with only_one(runtime_deploy.prepare_root() / "checkout-env.lock", wait=False, note="replacing a copy of Poolhouse"):
            for environment in environments:
                try:
                    done.extend(_replaced(checkout.resolve(), commit, environment))
                except (OSError, ValueError, KeyError, TypeError, csv.Error, subprocess.SubprocessError,
                        runtime_deploy.DeployError) as exc:
                    done.append(_not_replaced(environment, exc))
    except Busy:
        return done
    except (OSError, runtime_deploy.DeployError) as exc:   # the lock itself
        done.extend(_not_replaced(environment, exc) for environment in environments)
    return done


def _not_replaced(environment: Path, why: Exception) -> Repair:
    return Repair(False, f"the stale copy of Poolhouse in {environment} was not replaced: {' '.join(str(why).split())[:600]}")


def _tracked(checkout: Path, environment: Path) -> bool:
    """Whether git tracks a file in ``environment``, under whatever spelling of its name the filesystem accepts."""
    own = os.lstat(environment)
    for first in {path.split("/", 1)[0] for path in runtime_git.git(checkout, "ls-files", "-z").split("\0") if path}:
        with contextlib.suppress(OSError):
            if os.path.samestat(os.lstat(checkout / first), own):
                return True
    return False


def _replaced(checkout: Path, commit: str, environment: Path) -> Iterator[Repair]:
    if _tracked(checkout, environment):
        yield Repair(False, f"the stale copy of Poolhouse in {environment} was left: git tracks files in that folder")
        return
    runtime.confine_tests(environment)
    source = str(checkout / "src")
    if "\n" in source or "\r" in source:
        raise ValueError("a path file cannot name a folder with a line break in its path")
    project = tomllib.loads(runtime_git.git(checkout, "cat-file", "blob", f"{commit}:pyproject.toml"))["project"]
    if canonicalize_name(project["name"]) != "poolhouse":
        raise ValueError(f"pyproject.toml of {commit[:7]} is not Poolhouse's")
    with _site_packages(environment) as (site, python):
        held, copy = _copies(site)
        if not copy:
            return
        version = str(Version(project["version"]))
        own, path_file = f"poolhouse-{version}.dist-info", f"__editable__.poolhouse-{version}.pth"
        scripts = set()
        for name in held:
            info = site.info(name)
            if info is not None and stat.S_ISDIR(info.st_mode) and not redirected(info):
                with site.folder(name) as inside:
                    scripts |= {row[0] for row in csv.reader(io.StringIO(inside.read("RECORD")))
                                if row and SCRIPT.fullmatch(row[0].replace("\\", "/"))}
        for name in [each for each in site.names() if EDITABLE_FILES.fullmatch(each)]:
            site.remove(name)
        # Python before 3.13 reads a path file in the locale's encoding.
        encoding = "utf-8" if tuple(map(int, python.split("."))) >= (3, 13) else locale.getpreferredencoding(False)
        site.create(path_file, (source + "\n").encode(encoding))
        for name in ("poolhouse", own, *held):
            site.remove(name)
        _describe(site, own, project, checkout, [path_file, *sorted(scripts)])
    yield Repair(True, f"replaced the stale copy of Poolhouse {copy} in {environment} with an editable install of {checkout}")


def _describe(site: _Folder, name: str, project: dict, checkout: Path, beside: list[str]) -> None:
    """Write the ``dist-info`` folder ``name`` of an editable install of ``checkout``. The record that it is editable is written
    last, so a folder cut short is a stale copy to the next repair."""
    lines = ["Metadata-Version: 2.1", "Name: poolhouse", f"Version: {Version(project['version'])}"]
    if project.get("requires-python"):
        lines.append(f"Requires-Python: {project['requires-python']}")
    for extra, wanted in [("", project.get("dependencies", [])), *project.get("optional-dependencies", {}).items()]:
        if extra:
            lines.append(f"Provides-Extra: {canonicalize_name(extra)}")
        for text in wanted:
            want = Requirement(text)
            marks = [f"({want.marker})" if extra and want.marker else str(want.marker or "")]
            marks += [f'extra == "{canonicalize_name(extra)}"'] if extra else []
            want.marker = None
            mark = " and ".join(filter(None, marks))
            lines.append(f"Requires-Dist: {want}{f' ; {mark}' if mark else ''}")
    groups = {"console_scripts": project.get("scripts", {}), "gui_scripts": project.get("gui-scripts", {}),
              **project.get("entry-points", {})}
    files = {
        "METADATA": "\n".join(lines) + "\n",
        "WHEEL": "Wheel-Version: 1.0\nGenerator: poolhouse\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        "INSTALLER": "poolhouse\n",
        "entry_points.txt": "".join(f"[{group}]\n" + "".join(f"{key} = {value}\n" for key, value in entries.items()) + "\n"
                                    for group, entries in groups.items() if entries),
    }
    record = io.StringIO()
    csv.writer(record, lineterminator="\n").writerows(
        (path, "", "") for path in [*beside, *(f"{name}/{each}" for each in [*files, "direct_url.json", "RECORD"])])
    files["RECORD"] = record.getvalue()
    files["direct_url.json"] = json.dumps({"url": checkout.as_uri(), "dir_info": {"editable": True}})
    site.make(name)
    with site.folder(name) as inside:
        for each, text in files.items():
            inside.create(each, text.encode("utf-8"))
