"""How a source snapshot reads a person's files and writes its own, on POSIX and on native Windows.

POSIX says who may change a file by its owner's user id and its mode bits. Windows has neither (its user id is always 0 and its modes are made
up from the read-only flag and a name's extension): a person's own repository there is not held to the rule for Poolhouse's storage, and
Poolhouse's storage there is judged by its owner and grants (`poolhouse.windows_private`)."""
from __future__ import annotations

import os
from pathlib import Path

WINDOWS = os.name == "nt"
READ = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
"""How a source file is opened. Windows has no ``O_NOFOLLOW``: every open there follows an ``lstat`` that found a plain file and is
compared with it by `identity` once open, so a link swapped in is found."""
CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
"""How a capture makes each of its files: new, never through a link."""


def identity(info: os.stat_result) -> tuple[int, ...]:
    """What a file is and holds. Windows makes the execute bits up from a path's extension, which an open handle has not, and gives a
    path's change time but a handle's creation time as ``st_ctime``, so both are left out there."""
    if WINDOWS:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode & ~0o111, info.st_nlink
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_uid, info.st_mode, info.st_nlink)


def foreign(info: os.stat_result) -> bool:
    """Whether another account owns a file of a person's project. On Windows none is."""
    return not WINDOWS and info.st_uid != os.getuid()


def open_to_others(info: os.stat_result) -> bool:
    """Whether the group or world may write a file of a person's project. On Windows none may by this test."""
    return not WINDOWS and bool(info.st_mode & 0o022)


def private(info: os.stat_result) -> bool:
    """Whether a capture's own file or folder is this account's alone. On Windows each of them inherits the grants of the capture folder,
    which the capture checks once."""
    return WINDOWS or (info.st_uid == os.getuid() and not info.st_mode & 0o077)


def file_mode(info: os.stat_result, staged: bytes) -> bytes:
    """The Git mode of a regular file. Windows keeps no execute bit, so there the mode Git staged for it is kept, as Git itself does."""
    if WINDOWS:
        return b"100755" if staged == b"100755" else b"100644"
    return b"100755" if info.st_mode & 0o111 else b"100644"


def private_directory(path: Path) -> None:
    """Make a folder of Poolhouse's own storage. On Windows a mode makes Python write grants for the system and the administrators, so the
    folder takes the grants of the private folder it is made in instead."""
    path.mkdir(**({} if WINDOWS else {"mode": 0o700}))


def at(name: str, parent: int | str) -> tuple[str, int | None]:
    """``name`` in the directory ``parent`` as what to open and the descriptor to open it from: a descriptor on POSIX, a folder's path and
    none on Windows, which opens nothing relative to a descriptor."""
    return (str(Path(parent, name)), None) if isinstance(parent, str) else (name, parent)
