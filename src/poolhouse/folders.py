"""A directory held while names in it are read, made and moved, so no part of the path to it can be swapped under the caller.

POSIX holds a descriptor and names everything relative to it. Windows has no such call: there the folder is held by a handle that keeps it, and so
every folder above it, from being renamed or removed, each step is a real folder and no link or junction, and a name is used only when Windows reads
it as written (``name.``, ``name `` and a short alias such as ``GIT~1`` all open some other name).
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from poolhouse import files

if TYPE_CHECKING or os.name == "nt":   # pyright reads this tree as Linux, where the names would otherwise be unbound
    from poolhouse import files_windows

__all__ = ["Folder", "Pinned", "at", "child", "close", "create", "exchange", "open_folder", "open_read", "remove_tree", "rename_new", "runs",
           "set_mode", "spelled", "sync", "unlink"]

WINDOWS = os.name == "nt"
DEVICES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$", *(f"{kind}{digit}" for kind in ("com", "lpt") for digit in "0123456789¹²³")})
"""The names Windows reads as a device, whatever extension follows them."""
UNWRITABLE = frozenset('<>:"|?*\\/') | {chr(code) for code in range(32)}


class Pinned:
    """A Windows folder held by a handle that keeps it from being renamed or removed."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = files_windows.hold_directory(path)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            self.close()
            raise OSError(errno.ENOTDIR, "not a folder: a link, a junction or a file", str(path))

    def close(self) -> None:
        if self.handle is not None:
            files_windows.release(self.handle)
            self.handle = None


Folder = int | Pinned


def open_folder(path: Path, *, follow: bool = True) -> Folder:
    """``path`` held; without ``follow`` a link at ``path`` itself is an error."""
    if WINDOWS:
        return Pinned(Path(os.path.realpath(path)) if follow else Path(path))
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | (0 if follow else os.O_NOFOLLOW))


def child(folder: Folder, name: str, *, create: bool = False) -> Folder:
    """The folder ``name`` of ``folder``, never through a link; ``create`` makes it when it is missing."""
    spelled(folder, name)
    place, held = at(folder, name)
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(place, 0o755, dir_fd=held)
    if isinstance(folder, Pinned):
        made = Pinned(folder.path / name)
        spelled(folder, name)   # what was just made has the name asked for
        return made
    return os.open(place, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=held)


def close(folder: Folder) -> None:
    if isinstance(folder, Pinned):
        folder.close()
    else:
        os.close(folder)


def at(folder: Folder, name: str) -> tuple[str, int | None]:
    """``name`` in ``folder`` as what an ``os`` call takes and the descriptor it is relative to (none on Windows)."""
    return (str(folder.path / name), None) if isinstance(folder, Pinned) else (name, folder)


def spelled(folder: Folder, name: str) -> None:
    """`OSError` unless Windows reads ``name`` as it is written: what is there has this very name, and what would be made would get it."""
    if not isinstance(folder, Pinned):
        return
    if name in ("", ".", "..") or name[-1] in ". " or UNWRITABLE & set(name) or name.split(".")[0].rstrip(" ").casefold() in DEVICES:
        raise OSError(errno.EINVAL, "Windows reads this name as another one", name)
    found = files_windows.real_name(folder.path / name)
    if found is not None and found.casefold() != name.casefold():
        raise OSError(errno.EINVAL, f"this name opens {found}", name)


def open_read(folder: Folder, name: str) -> int:
    """A read descriptor of the file ``name``, which stays readable while the name is moved or removed."""
    place, held = at(folder, name)
    if isinstance(folder, Pinned):
        return files_windows.open_read(place, os.O_RDONLY)
    return os.open(place, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=held)


def create(folder: Folder, name: str, mode: int) -> int:
    """A write descriptor of the new file ``name``; `FileExistsError` when something has the name."""
    place, held = at(folder, name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.open(place, flags, mode, dir_fd=held)


def set_mode(descriptor: int, mode: int) -> None:
    if not WINDOWS:   # Windows keeps no mode bits, and its read-only flag would stop the file from being replaced
        os.fchmod(descriptor, mode)


def runs(mode: int) -> bool:
    """Whether ``mode`` says the file runs. Windows keeps no such bit, so there nothing is compared by it."""
    return not WINDOWS and bool(mode & 0o111)


def unlink(folder: Folder, name: str) -> None:
    place, held = at(folder, name)
    try:
        os.unlink(place, dir_fd=held)
    except PermissionError:
        if not isinstance(folder, Pinned) or os.lstat(place).st_mode & stat.S_IWRITE:
            raise
        Path(place).chmod(stat.S_IWRITE)   # Windows removes no read-only file
        Path(place).unlink()


def rename_new(folder: Folder, one: str, other: str) -> None:
    """Move ``one`` to ``other`` in ``folder``, never over something that is there."""
    if isinstance(folder, Pinned):
        files.promote_new(folder.path / one, folder.path / other)
    else:
        files.promote_new(one, other, source_fd=folder, target_fd=folder)


def exchange(folder: Folder, one: str, other: str) -> None:
    """Swap the two names in one step; `OSError` with ``ENOTSUP`` where the system has no such call."""
    if isinstance(folder, Pinned):
        raise OSError(errno.ENOTSUP, "Windows exchanges no two names in one step")
    files.swap(one, other, directory_fd=folder)


def remove_tree(path: str | os.PathLike[str]) -> None:
    """Remove the tree at ``path`` as far as it can be, and never raise: what a box left in it may refuse. Only Windows asks something of a file
    before it goes, as of the objects Git makes read-only: there the attribute is cleared on the entry and its removal tried once more. Nowhere
    else is a mode changed: through a link a box planted it would be that of a file outside the tree."""
    def again(remove: Callable[[str], object], failed: str, _error: BaseException) -> None:
        entry = Path(failed)
        if WINDOWS and remove in (os.unlink, os.rmdir) and not entry.is_symlink() and not entry.is_junction():
            with contextlib.suppress(OSError):
                entry.chmod(stat.S_IWRITE)
                remove(failed)

    shutil.rmtree(path, onexc=again)


def sync(folder: Folder) -> None:
    if not isinstance(folder, Pinned):   # Windows flushes no folder
        os.fsync(folder)
