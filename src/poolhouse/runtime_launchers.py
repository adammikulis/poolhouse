"""Owned console entrypoints for selected immutable runtimes."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from poolhouse import runtime, windows_private
from poolhouse.files import promote
from poolhouse.log import warn

if os.name == "nt":
    from poolhouse import files_windows


def owned(path: Path) -> None:
    """Verify an existing launcher belongs to the current account."""
    runtime.plain(path)
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or (os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o022))
            or (os.name == "nt" and windows_private.launcher_problem(path))):
        raise OSError("runtime entrypoint must be an owned regular file")


def directory() -> Path:
    """Return the canonical Poolhouse command directory."""
    return runtime.directory().parent.parent / "bin"


def validate_entries(entries: object) -> dict[str, str]:
    """Check console script names and import targets."""
    if not isinstance(entries, dict) or not 1 <= len(entries) <= 256:
        raise ValueError("invalid runtime console entry points")
    for name, value in entries.items():
        if (not isinstance(name, str) or not re.fullmatch(r"poolhouse(?:-[a-z0-9-]+)?", name)
                or not isinstance(value, str)
                or not re.fullmatch(r"poolhouse(?:\.[a-z_][a-z0-9_]*)+:[a-z_][a-z0-9_]*", value)):
            raise ValueError("runtime entrypoint must belong to poolhouse")
    return entries


def entrypoints(chosen: runtime.Runtime) -> dict[str, str]:
    """Read the verified distribution's console script targets."""
    script = ("import json;from importlib.metadata import distribution;"
              "print(json.dumps({p.name:p.value for p in distribution('poolhouse').entry_points "
              "if p.group=='console_scripts'}))")
    done = subprocess.run([str(chosen.python), "-I", "-c", script], capture_output=True,
                          text=True, timeout=30, env=runtime.environment())
    if done.returncode or len(done.stdout) > 65536:
        raise OSError("the selected runtime does not list its console entry points")
    entries = json.loads(done.stdout)
    return validate_entries(entries)


_NAME = re.compile(r"poolhouse(?:-[a-z0-9-]+)?")
_PYTHON = re.compile(rb"^python = ('[^'\n]*')$", re.M)
_TAIL = re.compile(
    rb"os\.execve\(python, \[python, '-I', \*\[(?:'-m', '(?P<module>[a-z_.0-9]+)'"
    rb"|'-c', \"import sys;sys\.argv\[0\]='[a-z0-9-]+';from (?P<target>[a-z_.0-9]+) import (?P<function>[a-z_0-9]+);"
    rb"sys\.exit\((?P=function)\(\)\)\")\], \*sys\.argv\[1:\]\], env\)\n?\Z")
_EARLIER = ((b"'--background']", b"'--background', '--now']"),)
"""Bodies a template of an earlier build wrote differ from the current one by these substitutions (current text, earlier text)."""


def managed_target(path: Path) -> str | None:
    """The `module:function` a Poolhouse launcher file runs; None for any other file. The whole file must be the bytes a template wrote
    for that command (the current one, or an earlier one's), so an edited launcher, a file that only mentions one and a name
    that is no command's are never taken for one."""
    if not _NAME.fullmatch(path.name):
        return None
    try:
        owned(path)
        with path.open("rb") as stream:
            body = stream.read(65537)
    except OSError:
        return None
    python, tail = _PYTHON.search(body), _TAIL.search(body[-1024:])
    if len(body) > 65536 or python is None or tail is None:
        return None
    module, target, function = (tail[name].decode() if tail[name] else "" for name in ("module", "target", "function"))
    try:
        interpreter = Path(ast.literal_eval(python[1].decode()))
        for follow in (False, True):
            current = runtime.launcher_text(path, target or module, function, interpreter, follow_selection=follow)
            if body in (current, *(current.replace(now, before) for now, before in _EARLIER)):
                return f"{target}:{function}" if target else f"{module}:"
    except (ValueError, SyntaxError):
        return None
    return None


def retired_entries(entries: dict[str, str], directory: Path | None = None) -> tuple[runtime.Runtime | None, dict[str, str]]:
    """Commands this build no longer declares: every Poolhouse launcher in `directory`, however long ago it was written
    (a command dropped two builds back, or by an earlier launcher template, stays in the folder otherwise and dies with
    `No module named ...`), and the previous runtime's own executables on Windows. Names alone never authorize deleting a file."""
    previous = runtime.available()
    retired: dict[str, str] = {}
    if os.name == "nt":
        old = entrypoints(previous) if previous is not None else {}
        retired = {name: value for name, value in old.items() if name not in entries}
    elif directory is not None and directory.is_dir():
        for path in sorted(directory.iterdir()):
            value = managed_target(path)
            if value is not None and path.name.casefold() not in {name.casefold() for name in entries}:
                retired[path.name] = value
    return previous, retired


_OLD, _SPENT = "retired", "dropped"
"""What a moved-aside launcher's name ends in: the old copy of a command, put back when the command is missing, or a copy nothing is to be
put back from."""
_COPY = re.compile(rf"\.(?P<command>poolhouse(?:-[a-z0-9-]+)?(?:\.exe)?)\.[0-9a-f]{{32}}\.(?P<kind>{_OLD}|{_SPENT})")
"""A moved-aside launcher's whole name. It starts with a dot, so it is no command's and no `poolhouse*` listing holds it."""
_PUT_BACK_TRIES = 5
_PUT_BACK_WAIT_S = 0.1
"""A scanner or an indexer holds a new file for a moment; a step that undoes a change waits that out."""


def held(directory: Path) -> list[str]:
    """The commands in `directory` whose launcher a process holds open, so that no swap can touch it (Windows only)."""
    if os.name != "nt" or not directory.is_dir():
        return []
    return sorted(path.name for path in directory.glob("poolhouse*.exe") if files_windows.held_open(path))


def staging(directory: Path) -> Path:
    """An empty file in `directory` for a launcher's new contents, to be handed to `replace_files`."""
    fd, made = tempfile.mkstemp(dir=directory, suffix=".tmp")
    os.close(fd)
    return Path(made)


def _aside(target: Path, kind: str = _OLD) -> Path:
    return target.with_name(f".{target.name}.{uuid.uuid4().hex}.{kind}")


def _copies(directory: Path) -> list[tuple[Path, str, str]]:
    """The moved-aside launchers of this account in `directory`, oldest contents first, each with its command and kind. A file that only
    has such a name (a link, another account's) is not one, and nothing here touches it."""
    found = []
    for path in directory.glob(".poolhouse*"):
        if (match := _COPY.fullmatch(path.name)) is None:
            continue
        try:
            owned(path)
            found.append((path.stat().st_mtime_ns, path, match["command"], match["kind"]))
        except OSError:
            continue
    return [(path, command, kind) for _age, path, command, kind in sorted(found)]


def _sweep(directory: Path, *, superseded: bool) -> None:
    """Delete the copies nothing needs; Windows refuses one that is running, which a later call deletes. An old copy goes only when every
    change was made (`superseded`) and its command is there: after a failure it may be the only one left."""
    for path, command, kind in _copies(directory):
        if kind == _SPENT or (superseded and (directory / command).exists()):
            with suppress(OSError):
                path.unlink()


def repair(directory: Path) -> list[str]:
    """Put back each command that is missing and has an old copy (a swap that was killed, or an undo that failed); the names put back."""
    if not directory.is_dir():
        return []
    latest = {command: path for path, command, kind in _copies(directory) if kind == _OLD}
    restored = []
    for command, kept in latest.items():
        target = directory / command
        if target.exists() or target.is_symlink():
            continue
        try:
            promote(kept, target)
            restored.append(command)
        except OSError as why:
            warn(f"could not put the launcher {command} back from {kept.name}: {why}")
    return restored


def _put_back(target: Path, kept: Path | None) -> None:
    """Undo one change of `replace_files`: `kept` holds what `target` was, None when there was nothing. Tried again while the file is held."""
    for attempt in range(1, _PUT_BACK_TRIES + 1):
        try:
            if kept is not None and target.exists() and kept.samefile(target):
                kept.unlink()   # never replaced: the two names are one file, and renaming one onto the other does nothing
                return
            if os.name == "nt" and target.exists():
                promote(target, _aside(target, _SPENT))   # the new one may be running by now, which forbids deleting it but not renaming it
            if kept is not None:
                promote(kept, target)
            else:
                target.unlink(missing_ok=True)
            return
        except OSError:
            if attempt == _PUT_BACK_TRIES:
                raise
            time.sleep(_PUT_BACK_WAIT_S * attempt)


def _drop_copies(target: Path) -> None:
    """A command removed on purpose is never put back: its old copies (one may be running) say so in their names."""
    for path, command, kind in _copies(target.parent):
        if command == target.name and kind == _OLD:
            with suppress(OSError):
                promote(path, _aside(target, _SPENT))


def replace_files(changes: Mapping[Path, Path | None]) -> None:
    """Give each launcher its staged file (None removes it): every change is made, or none of them stays.

    Windows refuses to overwrite or delete the image of a running process (the host runs `poolhouse-traind.exe`) and allows renaming
    it, so there the old file is moved aside first. Elsewhere it is linked aside, and the name is never absent."""
    done: list[tuple[Path, Path | None]] = []
    complete = False
    try:
        for target, staged in changes.items():
            kept = None
            if target.exists():
                kept = _aside(target)
                (promote if os.name == "nt" else os.link)(target, kept)
            done.append((target, kept))
            if staged is None:
                target.unlink(missing_ok=True)
            else:
                promote(staged, target)
        complete = True
    finally:
        for target, kept in [] if complete else reversed(done):
            try:
                _put_back(target, kept)
            except OSError as why:
                warn(f"could not put the launcher {target.name} back, its old copy is kept{f' as {kept.name}' if kept else ''}: {why}")
        if complete:
            for target in (target for target, staged in changes.items() if staged is None):
                _drop_copies(target)
        for directory in {target.parent for target in changes}:
            _sweep(directory, superseded=complete)


def _signature(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _matches_previous(target: Path, previous: runtime.Runtime | None, value: str) -> bool:
    if os.name == "nt":
        source = previous.python.parent / target.name
        owned(source)
        if target.stat().st_size != source.stat().st_size:
            return False
        with source.open("rb") as stream:
            expected = hashlib.file_digest(stream, "sha256").digest()
        with target.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").digest() == expected
    return managed_target(target) == value


def _retire(directory: Path, previous: runtime.Runtime | None, entries: dict[str, str]) -> None:
    if previous is not None and directory.resolve().is_relative_to(previous.prefix.resolve()):
        return  # An immutable runtime is kept for the agents already using it.
    if previous is None and os.name == "nt":
        return
    for name, value in entries.items():
        target = directory / (name + ".exe" if os.name == "nt" else name)
        if not target.exists() and not target.is_symlink():
            continue
        try:
            owned(target)
            identity = _signature(target)
            if _matches_previous(target, previous, value):
                owned(target)
                if _signature(target) == identity and _matches_previous(target, previous, value) and _signature(target) == identity:
                    replace_files({target: None})
                else:
                    warn(f"leaving retired command {name} unchanged: another writer changed it during deployment")
            else:
                warn(f"leaving retired command {name} unchanged: its contents are not the previous managed launcher")
        except OSError as why:
            warn(f"leaving retired command {name} unchanged: {why}")


def install(directory: Path, chosen: runtime.Runtime | None = None, *, follow_selection: bool = False) -> list[Path]:
    """Replace the selected distribution's owned console entrypoints atomically."""
    chosen = runtime.verify(chosen) if chosen is not None else runtime.selected()
    if chosen is None:
        raise OSError("select an immutable runtime before installing its launchers")
    runtime.confine_tests(directory)
    runtime.plain(directory)
    if (not directory.is_dir() or (os.name != "nt" and
            (directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o022))):
        raise OSError("launcher directory must belong to the current account")
    repair(directory)
    entries = entrypoints(chosen)
    previous, retired = retired_entries(entries, directory)
    targets = []
    for name, value in entries.items():
        target = directory / (name + ".exe" if os.name == "nt" else name)
        if os.name == "nt":
            owned(chosen.python.parent / target.name)
        if target.exists() or target.is_symlink():
            owned(target)
        targets.append((target, value.split(":")))
    staged: dict[Path, Path] = {}
    try:
        for target, (module, function) in targets:
            temporary = staged[target] = staging(directory)
            if os.name == "nt":
                shutil.copyfile(chosen.python.parent / target.name, temporary)
                runtime.protect(temporary)
            else:
                temporary.write_bytes(runtime.launcher_body(target, module, function, chosen, follow_selection=follow_selection))
                runtime.protect(temporary)
                temporary.chmod(0o700)
        replace_files(staged)
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)
    _retire(directory, previous, retired)
    return [target for target, _ in targets]
