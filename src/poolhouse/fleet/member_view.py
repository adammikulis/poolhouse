"""What one pool member may see of this daemon: its own jobs, files and transfers, and the files the owner shares.

A ``requester`` is the fingerprint of the member's compute certificate, or "" for the owner of this daemon, who sees everything. A member's files live in a
folder of its own under the daemon's files root; it reads the outputs of the jobs it asked for and the ``shared`` folder, and nothing else.

A member's jobs run in a box that writes only the ``out`` folder of its home (`isolation.member_jobs`). The daemon, which is not boxed,
writes nothing there but a new job's own folders (`job_folder`). It makes those, and reads and writes a member's home (`open_mine`,
`upload`), following no link: a job could otherwise point a name it made at a file of the owner between the daemon's check of a path and its
use. A name is compared as the disk compares it, so ``Out`` and ``./out`` are the out folder too.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import secrets
import stat
import time
import unicodedata
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, BinaryIO

from poolhouse.files import promote
from poolhouse.media import inline
from poolhouse.net import inline_media

from .files import safe_relpath, stream_digest
from .jobs import DaemonError

__all__ = [
    "JOBS",
    "MEMBERS",
    "OUT",
    "SHARED",
    "call_body",
    "file_path",
    "home",
    "in_home",
    "job_folder",
    "linkless",
    "new_job",
    "open_mine",
    "owns",
    "slots",
    "upload",
]

JOBS = "jobs"
MEMBERS = "members"
OUT = "out"
"""The folder of a member's home its boxed jobs write, and the daemon does not."""
SHARED = "shared"
"""The folder of the files root the owner puts what every member may read; no member writes it."""
SLOT_FIELDS = ("id", "id_task", "n_ctx", "is_processing", "speculative")
"""What a model server's slot says about capacity. Every other field may hold somebody's prompt or reply."""


def owns(by: str, requester: str) -> bool:
    """Whether what ``by`` asked for (a job's or a transfer's label) is ``requester``'s to see."""
    return not requester or by == requester or by.startswith(requester + "/")


def home(files_root: Path, requester: str) -> Path:
    """The folder ``requester`` reads, writes and runs its jobs in: the whole files root for the owner."""
    if not requester:
        return files_root
    mine = files_root / MEMBERS / requester
    mine.mkdir(parents=True, exist_ok=True)
    return mine


def _parts(relpath: str) -> tuple[str, ...]:
    """The names of ``relpath`` with ``.`` taken out, as the file system would walk them."""
    parts = tuple(part for part in Path(os.path.normpath(urllib.parse.unquote(relpath) or ".")).parts if part != ".")
    if not parts:
        raise DaemonError("empty path")
    return parts


def _first(relpath: str) -> str:
    """The first name of ``relpath`` as a disk that ignores case and Unicode form compares it: ``Out`` and ``./out`` are ``out``."""
    return unicodedata.normalize("NFC", _parts(relpath)[0]).casefold()


def file_path(files_root: Path, jobs: Mapping[str, Any], relpath: str, requester: str, *, write: bool = False) -> Path:
    """The file ``relpath`` names for ``requester``; `DaemonError` for a path that is not theirs to read, or to write."""
    if not requester:
        return safe_relpath(files_root, relpath)
    first, rest = _first(relpath), "/".join(_parts(relpath)[1:])
    if first == JOBS:
        job_id, _, inside = rest.partition("/")
        job = jobs.get(job_id)
        if write or job is None or not owns(job.by, requester) or not inside:
            raise DaemonError("a member reads the files of its own jobs, and writes none of them")
        return safe_relpath(files_root / JOBS / job_id, urllib.parse.quote(inside))
    if first == SHARED:
        if write or not rest:
            raise DaemonError("the shared folder is read by members and written by the owner")
        return safe_relpath(files_root / SHARED, urllib.parse.quote(rest))
    mine = home(files_root, requester)
    target = safe_relpath(mine, relpath)
    if write and (first == OUT or _inside(target, mine / OUT)):
        raise DaemonError("the out folder is written by a member's jobs alone")
    return target


def _inside(target: Path, folder: Path) -> bool:
    """Whether ``target`` or a folder above it is ``folder`` itself, by the file system's own identity of it, whatever the spelling."""
    try:
        held = folder.stat()
    except OSError:
        return False
    for each in (target, *target.parents):
        try:
            seen = each.stat()
        except OSError:
            continue
        if (seen.st_dev, seen.st_ino) == (held.st_dev, held.st_ino):
            return True
    return False


def in_home(relpath: str) -> bool:
    """Whether ``relpath`` names a file of the member's own home rather than a job's record or the shared folder."""
    return _first(relpath) not in (JOBS, SHARED)


NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
NOWAIT = getattr(os, "O_NONBLOCK", 0)
"""Opening a pipe a job left under a file's name returns at once, to be refused, rather than waiting for its other end."""
FOLDER = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | NOFOLLOW


def linkless() -> bool:
    """Whether this system opens a file relative to a folder without following links, which `open_mine` and `upload` need."""
    return os.open in os.supports_dir_fd and bool(NOFOLLOW)


def _folder(top: Path, parts: tuple[str, ...], *, create: bool = False) -> int:
    """The folder that holds ``parts[-1]`` under ``top``, each folder opened from the one before it and none a link."""
    folder = os.open(top, FOLDER)
    try:
        for part in parts[:-1]:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=folder)
            inner = os.open(part, FOLDER, dir_fd=folder)
            os.close(folder)
            folder = inner
    except OSError:
        os.close(folder)
        raise DaemonError("not found") from None
    return folder


def job_folder(member_home: Path, *names: str) -> None:
    """Make the folders ``names`` under ``member_home``, each inside the one before it, following no link. An earlier job of the member may
    have left a link or a file where one belongs (``out`` is its to write): that name is removed, never what it points at."""
    if not linkless():   # no system without it boxes a member's job, so no job left anything there
        member_home.joinpath(*names).mkdir(parents=True, exist_ok=True)
        return
    folder = os.open(member_home, FOLDER)
    try:
        for name in names:
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=folder)
            if not stat.S_ISDIR(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode):
                os.unlink(name, dir_fd=folder)
                os.mkdir(name, 0o700, dir_fd=folder)
            inner = os.open(name, FOLDER, dir_fd=folder)
            os.close(folder)
            folder = inner
    except OSError as exc:
        raise DaemonError(f"cannot make the job's folder: {exc.strerror}") from None
    finally:
        os.close(folder)


def _plain(fd: int) -> None:
    """Refuse what ``fd`` opened unless it is an ordinary file of one name."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise DaemonError("not found")


def open_mine(files_root: Path, requester: str, relpath: str) -> BinaryIO:
    """The file ``relpath`` of ``requester``'s home opened for reading with no link followed on the way; `DaemonError` for a link, a
    folder, a file with another name elsewhere or one that is not there. A member's boxed job writes its ``out`` folder, so a name
    there may change between a check and a use; this reads only what the name is when it is opened."""
    safe_relpath(home(files_root, requester), relpath)   # the same names refused as anywhere else
    if not linkless():
        raise DaemonError("not found")
    parts = _parts(relpath)
    folder = _folder(home(files_root, requester), parts)
    try:
        fd = os.open(parts[-1], os.O_RDONLY | NOFOLLOW | NOWAIT, dir_fd=folder)
    except OSError:
        raise DaemonError("not found") from None
    finally:
        os.close(folder)
    _plain(fd)
    return os.fdopen(fd, "rb")


def upload(files_root: Path, requester: str, relpath: str, body: bytes, *, offset: int, complete: bool,  # noqa: PLR0913 - one keyword per part of an upload
           want: str) -> tuple[int, dict[str, Any], dict[str, str]]:
    """Write ``body`` at ``offset`` of the upload ``relpath`` of ``requester``'s home, as ``(status, answer, headers)``. Every folder on
    the way and the ``.part`` file are opened without following a link, and the finished file is renamed into the same folder, so a
    name planted anywhere on the way leads nowhere but where it is."""
    parts = _parts(relpath)
    folder = _folder(home(files_root, requester), parts, create=True)
    name, partial = parts[-1], parts[-1] + ".part"
    try:
        try:
            fd = os.open(partial, os.O_RDWR | os.O_CREAT | NOFOLLOW | NOWAIT, 0o600, dir_fd=folder)
        except OSError as exc:
            raise DaemonError(f"cannot write {relpath}: {exc.strerror}") from None
        _plain(fd)
        with os.fdopen(fd, "r+b") as held_file:
            held = os.fstat(fd).st_size
            if offset > held:
                return 416, {"error": "cannot resume past what this daemon holds", "held": held, "requested_offset": offset}, \
                    {"Content-Range": f"bytes */{held}"}
            held_file.truncate(offset)
            held_file.seek(offset)
            held_file.write(body)
            held_file.flush()
            size = os.fstat(fd).st_size
            if not complete:
                return 200, {"ok": True, "partial": relpath + ".part", "bytes": size}, {}
            got = stream_digest(held_file)
            if want and not hmac.compare_digest(got, want):
                os.unlink(partial, dir_fd=folder)
                return 422, {"error": "checksum mismatch, upload discarded", "expected": want, "got": got}, {}
            try:
                promote(Path(partial), Path(name), directory_fd=folder)
            except (OSError, ValueError) as exc:
                raise DaemonError(f"cannot write {relpath}: {exc}") from None
            return 200, {"ok": True, "path": relpath, "bytes": size, "sha256": got}, {}
    finally:
        os.close(folder)


def new_job(files_root: Path, requester: str, files: Sequence[tuple[str, str, str]]) -> tuple[str, str, list[str]]:
    """``(identity, folder, arguments)`` of a new job of ``requester``'s. The folder is the one it starts in, under its ``out``, which no
    upload writes; each shipped file (flag, filename, text) is written there, following no link, and the arguments name them."""
    job_id = f"{int(time.time())}-{secrets.token_hex(3)}"
    mine = home(files_root, requester)
    job_folder(mine, OUT, job_id, "given")
    folder = Path(os.path.realpath(mine)) / OUT / job_id
    placed: list[str] = []
    for flag, name, text in files:
        relpath = f"{OUT}/{job_id}/given/{name}"
        upload(files_root, requester, urllib.parse.quote(relpath), text.encode(), offset=0, complete=True, want="")
        placed += [flag, str(folder / "given" / name)]
    return job_id, str(folder), placed


def call_body(path: str, content_type: str, body: bytes, fetch: inline_media.Fetch = inline_media.fetched) -> bytes:
    """What a member's model call to ``path`` is passed on with: an uploaded recording as it is, else a JSON object whose pictures, sound
    and files are inside it, each public link fetched into it first (`net.inline_media`), written out again so that the model server reads
    exactly what was checked. `ValueError` for anything else."""
    if path == "/v1/audio/transcriptions" and content_type.startswith("multipart/form-data"):
        return body
    try:
        asked = json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError("another device's model call is a JSON object") from None
    if not isinstance(asked, dict):
        raise ValueError("another device's model call is a JSON object")
    asked = inline_media.carried(asked, fetch)
    inline.inline_bytes(asked)
    return json.dumps(asked).encode()


def slots(raw: bytes) -> bytes:
    """A model server's ``/slots`` answer with only each slot's capacity numbers; `ValueError` for any other shape."""
    rows = json.loads(raw)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("not a list of slots")
    return json.dumps([{name: row[name] for name in SLOT_FIELDS if isinstance(row.get(name), (bool, int))}
                       for row in rows]).encode()
