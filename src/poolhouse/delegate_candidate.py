"""What a delegate's passes changed: the change as a reviewer reads it, found by comparing the folder with the copy taken before the work."""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import safelaunch, secretpaths
from poolhouse.activity import source_snapshot
from poolhouse.guard import harnesses
from poolhouse.isolation import publication

__all__ = ["Edit", "Folder", "diff", "git", "instructs", "listed", "size", "stage", "stamp"]

SHOWN_BYTES = 512 << 10
"""The largest file whose lines a change shows; a larger one, or one that is not text, is only named."""
FOLDER_BYTES = 512 << 20
"""The most a folder may hold for a copy of it to be taken."""
CUT = "\n[the change is cut here: read the files themselves]"
_NAMED = frozenset(publication.fold(each) for each in harnesses.names())
_ROW = re.compile(r"(?:added|deleted|changed) .*? \((?:\+(\d+) -(\d+)|not shown: [^)]*)\)")
"""The line `diff` begins with for one file."""


def instructs(path: str) -> bool:
    """Whether ``path`` is a name a coding tool reads instructions or settings from (`guard.harnesses`), at any depth."""
    return any(part in _NAMED for part in publication.fold(path).split("/"))


@dataclass(frozen=True, slots=True)
class Edit:
    """One changed file: its path and where its bytes were before and are after, None on the side that has none."""

    path: str
    before: Path | None
    after: Path | None


def stamp(root: Path) -> str:
    """One short name for what the files of ``root`` (`listed`) are now: it differs once any of them, or which they are, does."""
    digest = hashlib.sha256()
    for name in listed(root):
        path = root / name
        if path.is_symlink():
            held = b"l" + os.fsencode(path.readlink())
        else:
            with path.open("rb") as stream:
                held = (b"x" if path.stat().st_mode & 0o111 else b"f") + hashlib.file_digest(stream, "sha256").digest()
        digest.update(os.fsencode(name) + b"\0" + held + b"\0")
    return digest.hexdigest()[:16]


def _held(path: Path | None) -> tuple[str, bytes] | None:
    """One side of a change as this process holds it: a link's target or a file's bytes, of a file too large to be shown only its digest."""
    if path is None:
        return None
    if path.is_symlink():
        return "link", os.fsencode(path.readlink())
    if path.stat().st_size > SHOWN_BYTES:
        with path.open("rb") as stream:
            return "file", b"\0" + hashlib.file_digest(stream, "sha256").digest()
    return "file", path.read_bytes()


def _written(target: Path, held: tuple[str, bytes] | None) -> Path | None:
    """``held`` written at ``target``, for `diff` to read; None for a side that has no file."""
    if held is None:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    if held[0] == "link":
        target.symlink_to(os.fsdecode(held[1]))
    else:
        target.write_bytes(held[1])
    return target


class Reviewed:
    """The changed files ``found`` as one review was given them, so that a later one can be shown only what has changed since. They are held in
    this process: a program the work runs can write any folder."""

    def __init__(self, found: Sequence[Edit]) -> None:
        self.sides = {each.path: (_held(each.before), _held(each.after)) for each in found}

    def since(self, found: Sequence[Edit]) -> str:
        """What differs between those files and the changed files ``found`` now, as `diff` gives it; a file put back is shown as changed back."""
        now = {each.path: each for each in found}
        with tempfile.TemporaryDirectory(prefix="poolhouse-reviewed-") as folder:
            made = []
            for path in sorted(self.sides.keys() | now.keys()):
                was = self.sides[path][1] if path in self.sides else _held(now[path].before)
                current = _held(now[path].after) if path in now else self.sides[path][0]
                if was != current:
                    made.append(Edit(path, _written(Path(folder, "before", path), was), _written(Path(folder, "after", path), current)))
            return diff(made)


def _lines(path: Path | None) -> list[str] | None:
    """The lines of a side of a change; None for a file this does not show."""
    if path is None:
        return []
    try:
        if path.is_symlink():
            return [f"a link to {path.readlink()}\n"]
        if path.stat().st_size > SHOWN_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data else data.decode("utf-8", "replace").splitlines(keepends=True)


def diff(changes: Sequence[Edit], limit: int = 0) -> str:
    """``changes`` as text: one line a file with the lines it gained and lost, then a unified diff of each; cut at ``limit`` characters."""
    if not changes:
        return "no file was changed"
    names, bodies = [], []
    for each in changes:
        mark = "added" if each.before is None else "deleted" if each.after is None else "changed"
        old, new = _lines(each.before), _lines(each.after)
        if old is None or new is None:
            names.append(f"{mark} {each.path} (not shown: too large or not text)")
            continue
        made = list(difflib.unified_diff(old, new, f"a/{each.path}" if each.before else "/dev/null",
                                         f"b/{each.path}" if each.after else "/dev/null"))
        added = sum(line.startswith("+") for line in made[2:])
        removed = sum(line.startswith("-") for line in made[2:])
        names.append(f"{mark} {each.path} (+{added} -{removed})")
        bodies.append("".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in made))
    text = "\n".join(names) + "\n\n" + "".join(bodies)
    return text[:limit] + CUT if limit and len(text) > limit else text


def size(text: str) -> str:
    """How big the change that `diff` gave as ``text`` is: its files and the lines they gained and lost; empty for a text that lists no file."""
    rows = [found for line in text.split("\n\n", 1)[0].splitlines() if (found := _ROW.fullmatch(line))]
    added, removed = (sum(int(each.group(side) or 0) for each in rows) for side in (1, 2))
    return f"{len(rows)} file(s), +{added} -{removed} lines" if rows else ""


def _run_git(folder: str | Path, command: str, args: Sequence[str], env: Mapping[str, str] | None = None) -> bytes:
    """Run one named Git operation in a closed environment."""
    program = safelaunch.which("git")
    if not program:
        raise ValueError("git is not installed")
    options = {"status": ("--ignore-submodules=dirty",),
               "diff": ("--ignore-submodules=dirty", "--submodule=short", "--no-ext-diff", "--no-textconv")}
    args = list(args)
    boundary = args.index("--") if "--" in args else len(args)
    args[boundary:boundary] = options.get(command, ())
    argv = [program, "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "commit.gpgSign=false",
            "--literal-pathspecs", "--no-optional-locks", "-C", str(folder), command, *args]
    try:
        done = subprocess.run(argv, env={**source_snapshot.git_environment(), **(env or {})}, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as why:
        raise ValueError(f"git did not end within {why.timeout:.0f}s") from why
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ValueError(f"git failed with status {done.returncode}" + (f": {said[-1][:200]}" if said else ""))
    return done.stdout


def git(folder: str | Path, command: str, *args: str, env: Mapping[str, str] | None = None) -> bytes:
    """Read or operate on Git metadata. Snapshot staging is provided separately by `stage`."""
    if command.startswith("-") or command == "add":
        raise ValueError("expected a Git operation; use stage for snapshot files")
    return _run_git(folder, command, args, env)


def stage(folder: str | Path, path: str, index: Path) -> None:
    """Stage one literal snapshot path in the caller-owned temporary index, never the checkout's index."""
    env = {"GIT_INDEX_FILE": str(index)}
    top = Path(os.fsdecode(git(folder, "rev-parse", "--show-toplevel", env=env).removesuffix(b"\n")))
    marked = []
    for row in git(top, "ls-files", "-s", "-v", "-z", env=env).split(b"\0"):
        fields, _, name = row.partition(b"\t")
        if not fields.startswith(b"H 160000 "):
            continue
        nested = top / os.fsdecode(name)
        if not os.path.lexists(nested / ".git"):
            continue
        try:
            head = _run_git(nested, "rev-parse", ("--verify", "HEAD"), {"GIT_DIR": str(nested / ".git")}).strip()
        except ValueError:
            continue
        if os.path.normpath(str(top / path)) == os.path.normpath(str(nested)) and head != fields.split()[2]:
            git(top, "update-index", "--add", "--cacheinfo", f"160000,{head.decode()},{os.fsdecode(name)}", env=env)
        marked.append(os.fsdecode(name))
    if marked:
        git(top, "update-index", "--assume-unchanged", "--", *marked, env=env)
    try:
        _run_git(folder, "add", ("--force", "--", path), env)
    finally:
        if marked:
            git(top, "update-index", "--no-assume-unchanged", "--", *marked, env=env)


def listed(root: Path) -> list[str]:
    """The files of ``root``: those git lists (held and new ones it does not ignore), else every file; never a credential name or build junk."""
    if os.path.lexists(root / ".git"):
        found = [os.fsdecode(each) for each in git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0") if each]
    else:
        found = [(Path(folder) / name).relative_to(root).as_posix()
                 for folder, dirs, names in os.walk(root) if not dirs.__setitem__(slice(None), [d for d in dirs if d != ".git"])
                 for name in names]
    return sorted({name for name in found if not secretpaths.name_hit(name) and not publication.junk(name)
                   and ((root / name).is_file() or (root / name).is_symlink())})


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target.symlink_to(source.readlink())
    else:
        shutil.copyfile(source, target)


class Folder:
    """The folder ``root`` as it was when this was made, copied into ``held``: what a run is compared with. ValueError for a folder larger than
    `FOLDER_BYTES`."""

    def __init__(self, root: Path, held: Path) -> None:
        self.root, self.held = root, held
        self.names = listed(root)
        size = sum((root / name).lstat().st_size for name in self.names)
        if size > FOLDER_BYTES:
            raise ValueError(f"the folder holds {size} bytes, more than the {FOLDER_BYTES} a copy of it may take")
        for name in self.names:
            _copy(root / name, held / name)

    def edits(self) -> list[Edit]:
        """What differs from the copy now."""
        now = set(listed(self.root))
        found = []
        for name in sorted(now | set(self.names)):
            old = self.held / name if name in self.names else None
            new = self.root / name if name in now else None
            if old is None or new is None or old.is_symlink() != new.is_symlink() or _lines_differ(old, new):
                found.append(Edit(name, old, new))
        return found

    def copy(self, into: Path) -> None:
        """The folder as it is now, copied into ``into`` for a reviewer to read, but each instruction or settings name as it was before the work."""
        now = {name for name in listed(self.root) if not instructs(name)}
        for name in sorted(now | {name for name in self.names if instructs(name)}):
            _copy((self.held if instructs(name) else self.root) / name, into / name)


def _lines_differ(old: Path, new: Path) -> bool:
    if old.is_symlink():
        return old.readlink() != new.readlink()
    return old.read_bytes() != new.read_bytes()
