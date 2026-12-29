"""Applying one verified change set to the person's checkout without ever overwriting a version it has not verified.

The parent acts with the person's authority on paths the agent chose, and the person's editors write the same files meanwhile, so each path
is applied in five steps that pin the read of the live file to the write (docs/design-isolated-launcher.md, 4.4.3): hold the live file and
record it, prepare the result beside it, exchange the two names in one operation, verify that the displaced version is the one held, and
either unlink it (it equals the base) or exchange back and keep the agent's version. A file that nothing else can give back (an `Edit` with
`kept_first`) has the bytes it displaces copied, through the held descriptor, into a read-only file named by their digest before anything is
changed. A record of the intended writes is written first, so a crash leaves a state `recover` completes or rolls back by the same
verification. A symbolic link is a version like a file's: what it holds is its target, read without following it. Nothing here decides what
may be applied: that is decided before, by `isolation.publication`, and arrives as `Edit`s. Every name is used in a folder that is held
(`folders`): Windows exchanges no two names in one step, so there the claim is taken, and a file another program keeps from being replaced stays.
Windows also lets nobody save over a file that is held open, so there the live file is read by its name and held by nothing.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import stat
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import folders
from poolhouse.folders import Folder

__all__ = ["Edit", "Outcome", "Places", "apply", "recover"]

TEMP = ".poolhouse-apply-"
CONFLICT = ".poolhouse-conflict-"
NO_EXCHANGE = (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS)


@dataclass(frozen=True, slots=True)
class Edit:
    """One path of the change set: the digest of the base (``None`` when the path was absent), the result bytes and mode, or ``link``, the target
    of the relative symbolic link the result is; both ``None`` to delete. ``was_link`` says the base is a link, whose digest is that of its
    target: a link found where the base is not one is refused. ``base_mode`` is the mode of the base file: a person who changed since whether
    it runs keeps their version. ``kept_first`` says that nothing but this call can give back the version an
    overwrite or a deletion displaces, so it is kept first, and the change stops where it cannot be."""

    path: str
    base: str | None
    data: bytes | None
    mode: int = 0o644
    link: str | None = None
    kept_first: bool = False
    was_link: bool = False
    base_mode: int | None = None

    @property
    def result(self) -> str | None:
        """The digest of what the path is to hold: the bytes, or the link's target; ``None`` for a deletion."""
        return digest(self.data if self.link is None else os.fsencode(self.link))


@dataclass(frozen=True, slots=True)
class Outcome:
    """What became of one path: ``applied``, ``unchanged`` (the live file already equalled the result), ``conflict`` (the person's version stays
    and the agent's is kept at ``kept``, and ``beside`` names the person's displaced version when two saves raced), ``refused`` (a link in the
    live path) or ``unkept`` (the displaced version could not be kept first, so nothing was changed); ``method`` says which of the exchange, the
    claim, the creation or the deletion was used, and ``restored`` the name an applied path's displaced version was kept under. ``refused``
    also covers a path that holds neither a file nor a link."""

    path: str
    state: str
    method: str = ""
    kept: Path | None = None
    beside: Path | None = None
    restored: str = ""


@dataclass(frozen=True, slots=True)
class Places:
    """Where an application writes besides the project: ``log`` receives the intent record and a line for each step; ``keep`` receives the agent's
    version of every path that was not applied; ``restore`` is the held folder (`folders.open_folder`) that receives the version every `kept_first` path
    displaces, before it is displaced; ``after`` is called with the path and the step reached after each step (a seam for a test to be the person
    saving at that moment)."""

    log: Path
    keep: Path
    restore: Folder
    after: Callable[[str, str], None] = lambda path, step: None


@dataclass(frozen=True, slots=True)
class Target:
    """The held folder and name of one path, with what a step needs besides: the edit, where the log and the kept versions go."""

    parent: Folder
    name: str
    edit: Edit
    log: Path
    keep: Path
    restore: Folder
    after: Callable[[str, str], None]


@dataclass(frozen=True, slots=True)
class Held:
    """The live version as step 1 held it: the digest read, the identity recorded, whether it is a link, and the descriptor of a file kept to the
    end (``None`` for a link, which has none, and on Windows, where a file held open cannot be saved over)."""

    descriptor: int | None
    digest: str
    identity: tuple[int, ...]
    link: bool = False


def digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read(descriptor: int, sink: Callable[[bytes], object] | None = None) -> tuple[str, tuple[int, ...]]:
    """The digest of what the descriptor holds from its start and the identity of the file: device, inode, size, modification time and mode. The
    change time is not in it: the exchange itself renames the held file, which moves its change time, and the digest read again through the
    held descriptor is what shows a write that came after step 1. ``sink`` is given every block read."""
    os.lseek(descriptor, 0, os.SEEK_SET)
    hasher = hashlib.sha256()
    while block := os.read(descriptor, 1 << 20):
        hasher.update(block)
        if sink is not None:
            sink(block)
    info = os.fstat(descriptor)
    return hasher.hexdigest(), (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)


def _stat(parent: Folder, name: str) -> os.stat_result:
    place, held = folders.at(parent, name)
    return os.stat(place, dir_fd=held, follow_symlinks=False)


def _look(parent: Folder, name: str, sink: Callable[[bytes], object] | None = None) -> tuple[str, tuple[int, ...]]:
    """`_read` for the link at ``name``: the digest of its target and its identity, never following it. ``OSError`` when it is not a link."""
    place, held = folders.at(parent, name)
    value = os.fsencode(os.readlink(place, dir_fd=held))
    info = _stat(parent, name)
    if sink is not None:
        sink(value)
    return hashlib.sha256(value).hexdigest(), (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)


def _hold(parent: Folder, name: str) -> Held | None:
    """The version at ``name``, held; ``None`` when nothing is there, ``OSError`` when it is neither a regular file nor a link."""
    folders.spelled(parent, name)
    try:
        info = _stat(parent, name)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return Held(None, *_look(parent, name), link=True)
    if not stat.S_ISREG(info.st_mode):
        raise OSError(errno.EINVAL, "neither a file nor a link")
    descriptor = folders.open_read(parent, name)
    try:
        held = Held(descriptor, *_read(descriptor))
    except OSError:
        os.close(descriptor)
        raise
    if not folders.WINDOWS:
        return held
    os.close(descriptor)
    return Held(None, held.digest, held.identity)


def _again(parent: Folder, held: Held, name: str, sink: Callable[[bytes], object] | None = None) -> tuple[str, tuple[int, ...]] | None:
    """The held version read once more: a file through its descriptor; what has none (a link, a Windows file) at the ``name`` that holds it now
    (``None`` when nothing of that kind is there)."""
    if held.descriptor is not None:
        return _read(held.descriptor, sink)
    try:
        if held.link:
            return _look(parent, name, sink)
        descriptor = folders.open_read(parent, name)
    except OSError:
        return None
    try:
        return _read(descriptor, sink)
    finally:
        os.close(descriptor)


def _directory(project: Path, parts: Sequence[str], *, create: bool = False) -> Folder:
    """The directory of a path, each component held without following a link, so a link in the live path is an error and never a way out.
    ``create`` makes a missing component (for a new file), by a make-directory relative to the one held, which never follows a link either."""
    folder = folders.open_folder(project)
    try:
        for part in parts:
            following = folders.child(folder, part, create=create)
            folders.close(folder)
            folder = following
    except OSError:
        folders.close(folder)
        raise
    return folder


def _keep(target: Target) -> Path:
    """Keep the agent's version of a path for the session to read, under a counter name the parent chooses and never the agent's own."""
    target.keep.mkdir(parents=True, exist_ok=True)
    kept = target.keep / f"v{len(list(target.keep.iterdir()))}-{uuid.uuid4().hex[:8]}.kept"
    kept.write_bytes(target.edit.data if target.edit.data is not None else (target.edit.link or "").encode())
    return kept


def _note(log: Path, record: dict) -> None:
    with log.open("a") as stream:
        stream.write(json.dumps(record) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _prepare(target: Target, mode: int) -> tuple[str, tuple[int, int]]:
    name = f"{TEMP}{uuid.uuid4().hex}"
    if target.edit.link is not None:
        place, held = folders.at(target.parent, name)
        os.symlink(target.edit.link, place, dir_fd=held)
        info = _stat(target.parent, name)
        return name, (info.st_dev, info.st_ino)
    descriptor = folders.create(target.parent, name, 0o600)
    try:
        os.write(descriptor, target.edit.data or b"")
        folders.set_mode(descriptor, mode)
        os.fsync(descriptor)
        info = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    return name, (info.st_dev, info.st_ino)


def _exchange(parent: Folder, one: str, other: str) -> str:
    """Put the names ``one`` and ``other`` in each other's place: by one exchange, or by claiming ``other`` and installing ``one`` over the
    gap with a rename that never replaces (the path is absent between the two)."""
    try:
        folders.exchange(parent, one, other)
        return "exchange"
    except OSError as error:
        if error.errno not in NO_EXCHANGE:
            raise
    claimed = f"{TEMP}{uuid.uuid4().hex}"
    folders.rename_new(parent, other, claimed)
    try:
        folders.rename_new(parent, one, other)
    except FileExistsError:   # a new file took the name between the two renames: the claimed version is kept beside it
        folders.rename_new(parent, claimed, _aside(other))
        raise
    except PermissionError:
        folders.rename_new(parent, claimed, other)
        raise
    folders.rename_new(parent, claimed, one)
    return "claim"


def _aside(name: str) -> str:
    """A name beside ``name`` for a version that has no place of its own."""
    return f"{name}{CONFLICT}{uuid.uuid4().hex[:8]}"


def _save(target: Target, held: Held) -> Outcome | None:
    """Keep the bytes the held file holds before anything displaces them, as a read-only file named by their digest in the restore directory,
    written through the held descriptor and made durable. ``None`` when they are kept; ``unkept`` when that cannot be written; a conflict when the
    file was saved while it was read, so what was read is not the version held."""
    directory, temp = target.restore, f"{TEMP}{uuid.uuid4().hex}"
    try:
        with os.fdopen(folders.create(directory, temp, 0o400), "wb") as stream:
            same = _again(target.parent, held, target.name, stream.write) == (held.digest, held.identity)
            stream.flush()
            os.fsync(stream.fileno())
        if same:
            with contextlib.suppress(FileExistsError):
                folders.rename_new(directory, temp, held.digest)
            folders.sync(directory)
    except OSError:
        return Outcome(target.edit.path, "unkept")
    finally:
        with contextlib.suppress(OSError):
            folders.unlink(directory, temp)
    if not same:
        return Outcome(target.edit.path, "conflict", kept=_keep(target))
    target.after(target.edit.path, "restored")
    return None


def _one(project: Path, edit: Edit, places: Places) -> Outcome:
    parts = Path(edit.path).parts
    try:
        parent = _directory(project, parts[:-1], create=edit.base is None and edit.result is not None)
    except OSError:
        return Outcome(edit.path, "refused")
    target = Target(parent, parts[-1], edit, places.log, places.keep, places.restore, places.after)
    try:
        return _apply(target)
    except PermissionError:
        if not folders.WINDOWS:
            raise
        # another program holds the file in a way that keeps it from being replaced: the person's version stays
        return Outcome(edit.path, "conflict", kept=_keep(target))
    finally:
        folders.close(parent)


def _mode(held: Held | None, edit: Edit) -> int:
    """The permission bits the result gets: those of the file it replaces, so what the person set stays, with the right to run it added or
    removed only where the edit says otherwise; the edit's own for a new file."""
    if held is None or held.link:
        return edit.mode & 0o755
    live, runs = held.identity[4] & 0o777, folders.runs(edit.mode)
    if runs == folders.runs(live):
        return live
    return live | (live & 0o444) >> 2 if runs else live & ~0o111


def _same(held: Held | None, edit: Edit) -> bool:
    """Whether the live path already is the result: the same kind, the same bytes or target, and for a file the same say on running it."""
    if held is None:
        return edit.result is None
    if held.digest != edit.result or held.link != (edit.link is not None):
        return False
    return held.link or _mode(held, edit) == held.identity[4] & 0o777


def _moved(held: Held | None, edit: Edit) -> bool:
    """Whether the live path is no longer the version the edit starts from: its bytes or target, its kind, or whether the file runs."""
    if (held.digest if held else None) != edit.base:
        return True
    if held is None:
        return False
    ran = edit.base_mode is not None and folders.runs(held.identity[4]) != folders.runs(edit.base_mode)
    return held.link != edit.was_link or (ran and not held.link)


def _apply(target: Target) -> Outcome:
    edit = target.edit
    try:
        held = _hold(target.parent, target.name)
    except OSError:
        return Outcome(edit.path, "refused")
    try:
        target.after(edit.path, "held")
        if _same(held, edit):
            return Outcome(edit.path, "unchanged")
        if held is not None and held.link and not edit.was_link:
            return Outcome(edit.path, "refused")
        if _moved(held, edit):
            return Outcome(edit.path, "conflict", kept=_keep(target))
        if held is not None and edit.kept_first and (stopped := _save(target, held)):
            return stopped
        if edit.result is None:
            return _delete(target, held)
        try:
            temp, ours = _prepare(target, _mode(held, edit))
        except OSError as error:
            if getattr(error, "winerror", None) != 1314:   # ERROR_PRIVILEGE_NOT_HELD: a link this account may not make
                raise
            return Outcome(edit.path, "refused")
        _note(target.log, {"path": edit.path, "step": "prepared", "temp": temp, "base": edit.base, "result": edit.result})
        target.after(edit.path, "prepared")
        if held is None:
            return _create(target, temp)
        try:
            method = _exchange(target.parent, temp, target.name)
        except (FileNotFoundError, FileExistsError):
            folders.unlink(target.parent, temp)
            return Outcome(edit.path, "conflict", kept=_keep(target))
        except PermissionError:
            if folders.WINDOWS:
                folders.unlink(target.parent, temp)
            raise
        _note(target.log, {"path": edit.path, "step": "swapped", "temp": temp, "base": edit.base, "result": edit.result})
        target.after(edit.path, "swapped")
        return _finish(target, held, temp, ours, method)
    finally:
        if held is not None and held.descriptor is not None:
            os.close(held.descriptor)


def _finish(target: Target, held: Held, temp: str, ours: tuple[int, int], method: str) -> Outcome:
    """Steps 4 and 5: the displaced version, read again (`_again`), must be what step 1 recorded."""
    edit, parent = target.edit, target.parent
    now = _again(parent, held, temp)
    at_temp = _stat(parent, temp)
    if now == (held.digest, held.identity) and (at_temp.st_dev, at_temp.st_ino) == held.identity[:2]:
        folders.unlink(parent, temp)
        _note(target.log, {"path": edit.path, "step": "done"})
        return Outcome(edit.path, "applied", method, restored=held.digest if edit.kept_first else "")
    here = _stat(parent, target.name)
    if (here.st_dev, here.st_ino) == ours:
        with contextlib.suppress(FileExistsError):   # saved again meanwhile: what was displaced goes beside it, below
            _exchange(parent, temp, target.name)
            folders.unlink(parent, temp)
            _note(target.log, {"path": edit.path, "step": "undone"})
            return Outcome(edit.path, "conflict", method, kept=_keep(target))
    aside = _aside(target.name)
    folders.rename_new(parent, temp, aside)
    _note(target.log, {"path": edit.path, "step": "conflict", "beside": aside})
    return Outcome(edit.path, "conflict", method, kept=_keep(target), beside=Path(aside))


def _create(target: Target, temp: str) -> Outcome:
    try:
        folders.rename_new(target.parent, temp, target.name)
    except FileExistsError:
        folders.unlink(target.parent, temp)
        return Outcome(target.edit.path, "conflict", "create", kept=_keep(target))
    _note(target.log, {"path": target.edit.path, "step": "done"})
    return Outcome(target.edit.path, "applied", "create")


def _delete(target: Target, held: Held | None) -> Outcome:
    edit, parent = target.edit, target.parent
    if held is None:
        return Outcome(edit.path, "unchanged")
    claimed = f"{TEMP}{uuid.uuid4().hex}"
    folders.rename_new(parent, target.name, claimed)
    _note(target.log, {"path": edit.path, "step": "claimed", "temp": claimed, "base": edit.base, "result": None})
    target.after(edit.path, "claimed")
    if _again(parent, held, claimed) == (held.digest, held.identity):
        folders.unlink(parent, claimed)
        _note(target.log, {"path": edit.path, "step": "done"})
        return Outcome(edit.path, "applied", "delete", restored=held.digest if edit.kept_first else "")
    try:
        folders.rename_new(parent, claimed, target.name)
        return Outcome(edit.path, "conflict", "delete", kept=_keep(target))
    except FileExistsError:
        aside = _aside(target.name)
        folders.rename_new(parent, claimed, aside)
        return Outcome(edit.path, "conflict", "delete", kept=_keep(target), beside=Path(aside))


def apply(project: str | os.PathLike[str], edits: Sequence[Edit], places: Places) -> list[Outcome]:
    """Apply ``edits`` to ``project`` one path at a time and say what became of each; the intent record is written before the first write."""
    root, log = Path(os.path.realpath(project)), places.log
    log.parent.mkdir(parents=True, exist_ok=True)
    _note(log, {"step": "intent", "paths": [{"path": e.path, "base": e.base, "result": e.result} for e in edits]})
    outcomes = [_one(root, edit, places) for edit in edits]
    _note(log, {"step": "finished"})
    return outcomes


def recover(project: str | os.PathLike[str], log: Path) -> list[Outcome]:
    """Complete or roll back what a crash left, by the verification of the five steps: a temporary name that holds the displaced version equal to
    the base is unlinked (the swap stands); one that holds anything else is exchanged back, so the person's newest version is live again."""
    root, last = Path(os.path.realpath(project)), {}
    for line in log.read_text().splitlines() if log.exists() else ():
        record = json.loads(line)
        if "path" in record:
            last[record["path"]] = record
    outcomes = []
    for path, record in last.items():
        if record["step"] in ("done", "undone", "conflict"):
            continue
        parts = Path(path).parts
        try:
            parent = _directory(root, parts[:-1])
        except OSError:
            continue
        try:
            outcomes.append(_recover_one(parent, parts[-1], record, path))
        finally:
            folders.close(parent)
    if last:
        _note(log, {"step": "recovered"})
    return outcomes


def _recover_one(parent: Folder, name: str, record: dict, path: str) -> Outcome:
    temp = record.get("temp", "")
    try:
        found = _hold(parent, temp)
    except OSError:
        return Outcome(path, "unchanged")
    if found is None:
        return Outcome(path, "unchanged")
    held = found.digest
    if found.descriptor is not None:
        os.close(found.descriptor)
    if record["step"] == "prepared":
        folders.unlink(parent, temp)
        return Outcome(path, "unchanged", "recovered")
    if held == record["base"]:
        folders.unlink(parent, temp)
        return Outcome(path, "applied", "recovered")
    if record["step"] == "swapped":
        _exchange(parent, temp, name)
        folders.unlink(parent, temp)
    else:
        folders.rename_new(parent, temp, name)
    return Outcome(path, "conflict", "recovered")
