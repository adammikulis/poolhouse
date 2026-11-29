"""Bounded parent provenance from private native Codex session headers."""
from __future__ import annotations

import datetime
import json
import os
import re
import stat
import uuid
from pathlib import Path

from poolhouse import home

if os.name == "nt":
    from poolhouse import windows_private

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MAX_FILES = 2048  # bound one native day directory, without walking session history
MAX_HEADER = 65536  # only the native metadata line is needed, never conversation content
ROOT_SOURCES = frozenset({"cli", "vscode", "exec"})


def _owned(path: Path, directory: bool = False) -> bool:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode):
        return False
    if os.name == 'nt':
        try:
            windows_private.validate(path)
        except ValueError:
            return False
        return (not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and not windows_private.storage_problem(path, base=True))
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


def _metadata_line(path: Path, identifier: str) -> dict:
    """Read the opened, ownership-checked file and reject a path swap before returning metadata."""
    if not _owned(path):
        raise ValueError('native session header must be an owned regular file')
    before = path.lstat()
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)
                or (os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o022))
                or not _owned(path)):
            raise ValueError('native session header ownership changed')
        text = stream.readline(MAX_HEADER + 1)
    if len(text) > MAX_HEADER:
        raise ValueError('native session header exceeds 64 KiB')
    row = json.loads(text)
    if not isinstance(row, dict) or not isinstance(row.get('payload'), dict):
        raise ValueError('native session header must hold a metadata object')
    payload = row['payload']
    if row.get('type') != 'session_meta' or payload.get('id') != identifier:
        raise ValueError('native session header does not match the actual native session')
    after = path.lstat()
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        raise ValueError('native session header changed while being read')
    return payload


def record(identifier: str, transcript: str = "") -> tuple[Path, dict]:
    """Read only the matching native metadata line, never a conversation or a credential."""
    if not isinstance(identifier, str) or not UUID.fullmatch(identifier):
        raise ValueError('native session identifier must be a UUID')
    root = Path(os.environ.get('CODEX_HOME') or home.user_home() / '.codex')
    sessions = root / 'sessions'
    if not _owned(root, True) or not _owned(sessions, True):
        raise ValueError('native Codex session directories must be owned and not writable by others')
    today = datetime.datetime.now(datetime.UTC).date()
    dates = [today, today - datetime.timedelta(days=1)]
    native = uuid.UUID(identifier)
    if native.version == 7:  # UUIDv7 encodes creation milliseconds, so old sessions need no history walk
        dates.append(datetime.datetime.fromtimestamp((native.int >> 80) / 1000, datetime.UTC).date())
    if isinstance(transcript, str):
        where = Path(transcript)
        try:
            parts = where.relative_to(sessions).parts
            if len(parts) == 4:
                dates.append(datetime.date(int(parts[0]), int(parts[1]), int(parts[2])))
        except (ValueError, TypeError):
            pass
    for date in dict.fromkeys(dates):
        folder = sessions / f'{date.year:04d}' / f'{date.month:02d}' / f'{date.day:02d}'
        try:
            if not all(_owned(path, True) for path in (folder.parent.parent, folder.parent, folder)):
                continue
            with os.scandir(folder) as files:
                for count, entry in enumerate(files):
                    if count >= MAX_FILES:
                        raise ValueError('native session folder exceeds the bounded lookup')
                    if not entry.name.startswith('rollout-') or not entry.name.endswith(f'-{identifier}.jsonl'):
                        continue
                    path = Path(entry.path)
                    return path, _metadata_line(path, identifier)
        except FileNotFoundError:
            continue
    raise ValueError('native session provenance is not available')


def metadata(identifier: str, transcript: str = "") -> dict:
    """The validated native metadata, without conversation contents."""
    return record(identifier, transcript)[1]


def root(identifier: str) -> None:
    """Require an actual root source before first-use registration; child headers never create roots.

    The header corroborates the native context. Node root proof, lineage and grants still authorize registration and work.
    """
    source = metadata(identifier).get('source')
    if not isinstance(source, str) or source not in ROOT_SOURCES:
        raise ValueError('native session source is not a recognized root')


def parent(event: dict) -> str:
    """The actual child header's native parent id, or a refusal when provenance is unavailable."""
    identifier = event.get('agent_id')
    payload = metadata(identifier, event.get('transcript_path', ''))
    source = payload.get('source')
    if not isinstance(source, dict):
        raise ValueError('native subagent header has no distinct parent')
    child = source.get('subagent')
    spawn = child.get('thread_spawn') if isinstance(child, dict) else None
    parent_id = spawn.get('parent_thread_id') if isinstance(spawn, dict) else None
    if not isinstance(parent_id, str) or not UUID.fullmatch(parent_id) or parent_id == identifier:
        raise ValueError('native subagent header has no distinct parent')
    return parent_id


def belongs(event: dict, identifier: str) -> None:
    """Refuse an ambient child whose native parent chain does not reach the event's root."""
    root = event.get('session_id')
    cursor = identifier
    for _ in range(8):
        cursor = parent({**event, 'agent_id': cursor})
        if cursor == root:
            return
    raise ValueError('native child lineage does not reach the event session within eight parents')
