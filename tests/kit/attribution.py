"""Which writes to the real state folders were a test's and which a person's or another run's, as the session guards ask it.

A snapshot of a folder is its files with their mtimes (`file_mtimes`); what changed between two is `changed_files`; `real_state_changes` leaves out
what a process outside this test session wrote (a running broker, another agent's test run, the keystore's own locks).
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

import psutil
import walkbound


def truncated_logs(before: dict[str, tuple[int, int]],
                   after: dict[str, tuple[int, int]]) -> list[str]:
    """The log files the same server wrote and something then shortened.

    Each value is ``(inode, size)``. A restart gives the name a new inode and a fresh
    file, which is a server this machine started, not a test; the same inode getting
    smaller is a truncation, which only a test does.
    """
    out = []
    for name, (was_ino, was_size) in before.items():
        now = after.get(name)
        if now is not None and now[0] == was_ino and now[1] < was_size:
            out.append(name)
    return sorted(out)


def settings_bytes(paths) -> dict[str, bytes | None]:
    """What each of ``paths`` holds right now, None for one that cannot be read.

    The settings files `home.moved` carries from the cache root to the state root: a test
    that escaped isolation would move a real one rather than only writing to it.
    """
    out: dict[str, bytes | None] = {}
    for one in paths:
        try:
            out[str(one)] = one.read_bytes()
        except OSError:
            out[str(one)] = None
    return out


def lease_entries(lease_file, older_lease) -> dict | None:
    """The lease file's entries by port, or None when there is no file.

    A file that is not the manager's JSON reads as {"?": bytes} so any rewrite of it
    still shows.
    """
    where = lease_file if lease_file.exists() else older_lease
    if not where.exists():
        return None
    try:
        held = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"?": where.read_bytes() if where.exists() else b""}
    return held if isinstance(held, dict) else {"?": held}


def ours(entry) -> bool:
    """Whether a lease entry was written by this test session -- its owner is this
    process, an ancestor or a descendant.

    A live ingest or a person's serve on this machine rewrites the real state file while
    the suite runs; that is theirs.
    """
    owner = entry.get("owner_pid") if isinstance(entry, dict) else None
    if not isinstance(owner, int):
        return True
    try:
        import psutil

        me = psutil.Process(os.getpid())
        tree = {me.pid, *(p.pid for p in me.parents()), *(p.pid for p in me.children(True))}
        # an owner that has gone and was never in this tree was somebody else's server
        # ending while the suite ran -- not ours
        return owner in tree
    except Exception:  # noqa: BLE001 - no psutil: judge by the pid alone
        return owner == os.getpid()


def points_at(link) -> str:
    """What ``link`` resolves to, or "" when there is nothing there."""
    try:
        return str(link.resolve(strict=True))
    except OSError:
        return ""


#: Top-level names in the real state root that something outside the suite rewrites (a running
#: broker's holders, record and lock, the edit guard's cache, the lease file and logs, which
#: `_real_cache_and_state_untouched` reads) or that hold built environments, not state.
LIVE_WRITERS = frozenset({"broker-leases.json", "broker.json", "broker.lock", "servers.json",
                          "servers.lock", "logs", "guard", "runtimes", "traind/env", "spec-venv", "llama.cpp",
                          "strata/engine", "venv"})

#: Paths below the state root that OTHER agents and test runs on the machine append to while this
#: run is going (every `poolhouse test` run ends by logging to `activity/`), so a write there says nothing about this run. A glob per path, and only logs
#: and the hub: the keystore, key files, manifests, canaries, honey, requests, credentials and the
#: sentinel's records stay guarded, because a test that reached for those would be an escape.
LIVE_PATHS = ("harness/*", "workspace-connections.json", "workspace-remote/*/worktree-lifecycle.db*", "activity/*/activity.log*", "activity/*/activity.log.lock",
              "sentinel/events.log*", "sentinel/anchor.log")


def _live(rel: str) -> bool:
    import fnmatch

    return rel.endswith(".key") is False and any(fnmatch.fnmatch(rel, g) for g in LIVE_PATHS)


def _external_keystore_lock(root: Path, rel: Path) -> bool:
    if rel.as_posix() not in ("keystore/state.lock", "keystore/flight.lock"):
        return False
    try:
        owner = int((root / rel).read_text(encoding="ascii")[:32].strip())
    except (OSError, ValueError, UnicodeError):
        return False
    return owner > 0 and not ours({"owner_pid": owner})


def _external_keystore_rate(root: Path, rel: Path) -> bool:
    if rel.as_posix() != "keystore/rate.json":
        return False
    try:
        record = json.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(record, dict) or type(record.get("writer_pid")) is not int:
        return False
    return record["writer_pid"] > 0 and not ours({"owner_pid": record["writer_pid"]})


def _external_harness_key(root: Path, rel: Path) -> bool:
    import re

    import psutil

    match = re.fullmatch(r"workspace/local-agents/([a-z0-9][a-z0-9._-]{0,47})-chats/harness/"
                         r"[0-9a-f]{12}/[0-9a-f]{24}/sessions/([1-9][0-9]{0,9})\.[0-9a-f]{64}\.key",
                         rel.as_posix())
    if match is None or ours({"owner_pid": int(match[2])}):
        return False
    try:
        process = psutil.Process(int(match[2]))
        saved = json.loads((root / 'workspace' / 'local-agents' / f'{match[1]}.json').read_text())
        if not isinstance(saved, dict) or type(saved.get('pid')) is not int:
            return False
        parent = next((parent for parent in process.parents() if parent.pid == saved.get('pid')), None)
        return parent is not None and parent.create_time() == saved.get('process_started')
    except (OSError, ValueError, psutil.Error):
        return False


def _external_scanner_snapshot(root: Path, rel: Path) -> int:
    try:
        beat = json.loads((root / rel).read_text())['payload']
        pid, started = beat['pid'], beat['started']
        if type(pid) is not int or pid <= 0 or ours({'owner_pid': pid}) or beat['running'] is not True:
            return 0
        process = psutil.Process(pid)
        born = process.create_time()
        values = (born, started, beat['beat'], beat['interval_s'])
        if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in values):
            return 0
        if beat['interval_s'] > 86400 or not process.is_running() or born > started or started > beat['beat']:
            return 0
        if beat.get('process_started', born) != born or not 0 <= time.time() - beat['beat'] <= 3 * beat['interval_s'] + 5:
            return 0
        return pid
    except (OSError, ValueError, KeyError, TypeError, psutil.Error):
        return 0


def _external_scanner_write(root: Path, rel: Path) -> bool:
    if rel.as_posix() not in ('sentinel/scanner.json', 'sentinel/scanner.json.prev', 'sentinel/state.lock'):
        return False
    if rel.name != 'state.lock':
        return bool(_external_scanner_snapshot(root, rel))
    try:
        words = (root / rel).read_text(encoding='ascii').split()
        pid = int(words[1]) if len(words) >= 2 and words[0] == 'pid' else int(words[0])
        return pid in {_external_scanner_snapshot(root, Path('sentinel/scanner.json')),
                       _external_scanner_snapshot(root, Path('sentinel/scanner.json.prev'))} and pid > 0
    except (OSError, ValueError, IndexError, UnicodeError):
        return False



def _activity_writer_user(process, user: int) -> bool:
    """Match an activity writer to the directory's operating-system account."""
    if hasattr(process, "uids"):
        return process.uids().real == user
    return (sys.platform == "win32" and user == 0
            and process.username() == psutil.Process().username())


def _external_activity_drop_write(root: Path, rel: Path) -> bool:
    if len(rel.parts) != 3 or rel.parts[0] != 'activity' or rel.name != 'drops.json':
        return False
    user = rel.parts[1].removeprefix('u-')
    if not rel.parts[1].startswith('u-') or not user.isascii() or not user.isdigit():
        return False
    try:
        record = json.loads((root / rel).read_text())
        pid, born, written = record['writer_pid'], record['writer_started'], record['writer_at']
        if type(pid) is not int or pid <= 0 or ours({'owner_pid': pid}):
            return False
        if type(born) not in (int, float) or type(written) not in (int, float):
            return False
        process = psutil.Process(pid)
        return (process.is_running() and process.create_time() == born
                and _activity_writer_user(process, int(user)) and born <= written
                and 0 <= time.time() - written <= 60)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, psutil.Error):
        return False

def _external_board_write(root: Path, rel: Path) -> bool:
    """Whether ``rel`` is under a directory a live process outside this session serves."""
    from tests.foreign_writers import served_by_foreign

    return served_by_foreign(root, rel, ours)


def _external_state_write(root: Path, rel: Path) -> bool:
    return (_external_keystore_lock(root, rel) or _external_board_write(root, rel)
            or _external_keystore_rate(root, rel)
            or _external_harness_key(root, rel) or _external_scanner_write(root, rel)
            or _external_activity_drop_write(root, rel))


def real_state_changes(root: Path, before: dict[str, int], after: dict[str, int]) -> list[str]:
    from tests.foreign_writers import held_by_foreign

    names = [n for n in changed_files(before, after) if not _external_state_write(root, Path(n))]
    foreign = held_by_foreign(root, [Path(n) for n in names]) if names else set()
    return [n for n in names if Path(n) not in foreign]


def file_mtimes(root: Path, skip: frozenset[str] = LIVE_WRITERS, *, attribute_external: bool = True) -> dict[str, int]:
    """Every file under ``root`` by relative path with its mtime in ns, leaving out the
    top-level names in ``skip`` and atomic-write temporaries; empty when ``root`` is absent."""
    live = skip is LIVE_WRITERS
    return walkbound.mtimes(root, skip, lambda rel: live and ((attribute_external and _external_state_write(root, rel)) or _live(rel.as_posix())))


def changed_files(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """The paths written, created or removed between two `file_mtimes` snapshots."""
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
