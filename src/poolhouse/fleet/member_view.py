"""What one pool member may see of this daemon: its own jobs, files and transfers, and the files the owner shares.

A ``requester`` is the fingerprint of the member's compute certificate, or "" for the owner of this daemon, who sees everything. A member's files live in a
folder of its own under the daemon's files root; it reads the outputs of the jobs it asked for and the ``shared`` folder, and nothing else.

A member's jobs run in a box that writes only the ``out`` folder of its home (`isolation.member_jobs`). The daemon, which is not boxed, never
writes there, and reads it only through `open_output`, which follows no link: a job could otherwise point a name it made at a file of the
owner between the daemon's check of a path and its use.
"""

from __future__ import annotations

import json
import os
import stat
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any, BinaryIO

from .files import safe_relpath
from .jobs import DaemonError

__all__ = ["JOBS", "MEMBERS", "OUT", "SHARED", "file_path", "home", "open_output", "owns", "slots"]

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


def file_path(files_root: Path, jobs: Mapping[str, Any], relpath: str, requester: str, *, write: bool = False) -> Path:
    """The file ``relpath`` names for ``requester``; `DaemonError` for a path that is not theirs to read, or to write."""
    if not requester:
        return safe_relpath(files_root, relpath)
    first, _, rest = urllib.parse.unquote(relpath).partition("/")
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
    if first == OUT and write:
        raise DaemonError("the out folder is written by a member's jobs alone")
    return safe_relpath(home(files_root, requester), relpath)


def in_output(relpath: str) -> bool:
    """Whether ``relpath`` of a member's home names something its jobs wrote (`OUT`)."""
    return urllib.parse.unquote(relpath).partition("/")[0] == OUT


def open_output(files_root: Path, requester: str, relpath: str) -> BinaryIO:
    """The file ``relpath`` of ``requester``'s `OUT` folder opened for reading, each folder on the way opened from the one before it and no
    link followed; `DaemonError` for a link, a folder, a file with another name elsewhere or one that is not there."""
    safe_relpath(home(files_root, requester), relpath)   # the same names refused as anywhere else
    if os.open not in os.supports_dir_fd:
        raise DaemonError("not found")   # no system without it boxes a member's job, so there is nothing a job wrote
    parts = Path(urllib.parse.unquote(relpath)).parts
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    folder = os.open(home(files_root, requester), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow)
    try:
        for part in parts[:-1]:
            inner = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow, dir_fd=folder)
            os.close(folder)
            folder = inner
        fd = os.open(parts[-1], os.O_RDONLY | nofollow, dir_fd=folder)
    except OSError:
        raise DaemonError("not found") from None
    finally:
        os.close(folder)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise DaemonError("not found")
    return os.fdopen(fd, "rb")


def slots(raw: bytes) -> bytes:
    """A model server's ``/slots`` answer with only each slot's capacity numbers; `ValueError` for any other shape."""
    rows = json.loads(raw)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("not a list of slots")
    return json.dumps([{name: row[name] for name in SLOT_FIELDS if isinstance(row.get(name), (bool, int))}
                       for row in rows]).encode()
