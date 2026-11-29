"""Whose command a Claude Code shell runs, read from the records the Bash hook keeps of every Bash and Monitor call.

The Bash hook (`scripts/hooks/claude-bash-guard`) keeps one record per call: who issued it, and a digest of the command. The line a
session start appends to the shell environment file runs `scripts/hooks/shell_identity.py` in each shell, which takes the record of its
command and names the caller there. Where a session's shells hold no such line, a subagent's shell carries the identity of the session
that started it and its record stays: `helper_above` then tells a program that a shell above it runs a subagent's command, whatever
form the command takes. The hook scripts load this file by path, so it imports the standard library, and `psutil` only where asked,
and it runs under the Python macOS ships.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

__all__ = ["KEPT_S", "SETTLED_S", "asked_for", "default_state_dir", "digest", "drop", "folder", "helper_above", "state_dir",
           "still_to_run", "untaken", "user_temp"]

STATE_ENV = "POOLHOUSE_HOOK_STATE"
"""Names another folder for what the hooks keep."""

DARWIN_USER_TEMP_DIR = 65537
"""`_CS_DARWIN_USER_TEMP_DIR` of the macOS `unistd.h`, for which Python has no name."""

KEPT_S = 3600
"""How long a record names its caller. A shell that starts later names nobody."""

SETTLED_S = 60
"""How long after a call's result its shell has surely started, a background one too."""

TRANSCRIPT_TAIL = 8 * 1024 * 1024
"""How much of the end of a transcript is searched for the result of a call."""

TRANSCRIPT_NEAR = 1024 * 1024
"""How much written after a call was recorded is searched too: the result of a call that never ran lands there, however much follows."""

STARTS_AFTER_S = 2.0
"""A call is recorded before its shell starts; this much later still counts, for the two clocks."""


def user_temp() -> Path:
    """This account's folder for passing files as the system names it, whatever `TMPDIR`, `TEMP` or `HOME` say: the hooks run with
    the environment of the harness, and a command, a sandboxed one too, with any other. macOS and Windows name a temporary folder
    for each account; elsewhere it is the cache folder in the home the password database names, which no other account can fill."""
    if sys.platform == "darwin":
        return Path(os.confstr(DARWIN_USER_TEMP_DIR))
    if os.name != "nt":
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir, ".cache")
    import ctypes

    held = ctypes.create_unicode_buffer(32768)
    failed = ctypes.windll.shell32.SHGetFolderPathW(None, 0x1C, None, 0, held)   # CSIDL_LOCAL_APPDATA
    if failed:
        raise OSError(f"Windows names no local application data folder for this account (error {failed:#x})")
    return Path(held.value, "Temp")


def default_state_dir() -> Path:
    """Where the hooks keep their memory when nothing names another folder."""
    owner = os.getuid() if hasattr(os, "getuid") else "user"
    return user_temp() / f"poolhouse-hooks-{owner}"


def state_dir() -> Path:
    """Where the hooks keep their small per-session memory; `scripts/hooks/hook_state.py` makes it."""
    named = os.environ.get(STATE_ENV)
    return Path(named) if named else default_state_dir()


def folder(root: Path, session: str) -> Path:
    """The records of the calls of ``session``."""
    return root / "shell" / hashlib.sha256(session.encode()).hexdigest()[:24]


def digest(command: str) -> str:
    """A digest of a command with what a shell's quoting and the harness's wrapping add taken out: quotes, backslashes, blanks and the
    redirect from the empty input."""
    plain = re.sub(r"[\s'\"\\]", "", command).replace("</dev/null", "")
    return hashlib.sha256(plain.encode("utf-8", "surrogatepass")).hexdigest()


def asked_for(shell_text: str) -> set[str]:
    """The digest of each command the text of a harness shell may be about to run: what follows `&& eval`, without the line that records
    the working directory afterwards."""
    plain = (re.sub(r"[\s'\"\\]", "", shell_text[found.end():]).replace("</dev/null", "")
             for found in re.finditer(r"&&\s*eval\s", shell_text))
    return {hashlib.sha256(re.sub(r"&&pwd-P>\|[^&;|]*-cwd$", "", one).encode("utf-8", "surrogatepass")).hexdigest() for one in plain}


def untaken(where: Path) -> list[tuple[Path, dict]]:
    """The records no shell has taken yet, oldest first."""
    out = []
    for path in sorted(where.glob("call-*.json")):
        try:
            held = json.loads(path.read_text())
            held["at"] = float(held["at"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        out.append((path, held))
    return out


def drop(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logging.getLogger(__name__).warning("poolhouse: the record of a command stays (%s)", type(error).__name__)


def results(transcript: str, starts: Iterable[int]) -> list[bytes]:
    """The lines of ``transcript`` that hold the result of a tool call, in the order written: of its last `TRANSCRIPT_TAIL` bytes and
    of the `TRANSCRIPT_NEAR` bytes from each of ``starts``; none when it cannot be read."""
    try:
        with Path(transcript).open("rb") as held:
            size = os.fstat(held.fileno()).st_size
            spans: list[list[int]] = []
            for begin, end in sorted([*((s, s + TRANSCRIPT_NEAR) for s in starts if 0 < s < size),
                                      (max(0, size - TRANSCRIPT_TAIL), size)]):
                if spans and begin <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], end)
                else:
                    spans.append([begin, end])
            found = []
            for begin, end in spans:
                held.seek(begin)
                found += [line for line in held.read(end - begin).split(b"\n") if b'"tool_result"' in line]
            return found
    except (OSError, ValueError):
        return []


def answered(call: str, lines: list[bytes]) -> tuple[bool, float | None] | None:
    """Whether the result ``lines`` show for the tool call ``call`` is an error and when it was written (None where the line does
    not say); None when they show no result for it."""
    for line in (line for line in reversed(lines) if call.encode() in line):
        try:
            entry = json.loads(line)
            found = [part for part in entry["message"]["content"]
                     if part.get("type") == "tool_result" and part.get("tool_use_id") == call]
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if found:
            try:
                at = datetime.fromisoformat(str(entry["timestamp"]).replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError):
                at = None
            return bool(found[0].get("is_error")), at
    return None


def results_of(records: Iterable[dict]) -> list[tuple[bool, float | None] | None]:
    """What `answered` says for the call of each of ``records`` in its caller's transcript; each transcript is read once."""
    asked = [(str(held.get("call") or ""), str(held.get("transcript") or ""), held.get("from")) for held in records]
    starts: dict[str, set[int]] = {}
    for call, transcript, start in asked:
        if call:
            starts.setdefault(transcript, set()).add(start if isinstance(start, int) else 0)
    read = {transcript: results(transcript, places) for transcript, places in starts.items()}
    return [answered(call, read[transcript]) if call else None for call, transcript, _ in asked]


def over(result: tuple[bool, float | None] | None) -> bool:
    """Whether the ``result`` of a tool call shows that no shell of it is still to start: it is an error (refused or denied, the call
    never ran), or it was written longer ago than a shell takes to start."""
    if result is None:
        return False
    failed, at = result
    return failed or (at is not None and time.time() - at > SETTLED_S)


def still_to_run(records: list[tuple[Path, dict]]) -> list[tuple[Path, dict]]:
    """``records`` without those whose call is over, which are dropped."""
    left = []
    ended = results_of(held for _, held in records)
    for number, (path, held) in enumerate(records):
        if over(ended[number]):
            drop(path)
        else:
            left.append((path, held))
    return left


def processes_above() -> list:
    """The processes above this one, nearest first; none when the system will not say."""
    import psutil

    try:
        return psutil.Process().parents()
    except (psutil.Error, OSError):
        return []


def shells_above(above: list) -> list[tuple[float, str]]:
    """When each of the processes ``above`` started, with each of its arguments that is the text of a harness shell (it holds
    `&& eval`)."""
    import psutil

    found = []
    for process in above:
        try:
            found += [(process.create_time(), word) for word in process.cmdline() if re.search(r"&&\s*eval\s", word)]
        except (psutil.Error, OSError):
            continue
    return found


def record_roots(above: list) -> list[Path]:
    """Every folder that may hold the hooks' records for the shells above this process. The command being judged chooses this
    process's environment, so what that names only adds a folder: the account's own is always read, as is each one a process
    ``above`` was started with, which a command cannot change."""
    import psutil

    named = [os.environ.get(STATE_ENV)]
    for process in above:
        try:
            named.append(process.environ().get(STATE_ENV))
        except (psutil.Error, OSError):
            continue
    return list(dict.fromkeys([default_state_dir(), *(Path(one) for one in named if one)]))


def helper_above(node: Path | None = None) -> str:
    """The harness id of the subagent whose command a shell above this process runs, as the hooks' records (`record_roots`) show
    it; an empty string when none shows one. Where ``node``, the state folder of the client that is about to write, is given, a
    record counts only if that client has held a token on the record's board, or the record names none: a subagent of another
    node's board is none of this one's.

    A shell that ran the line which names callers took its record, so a record that stays was kept for a shell that ran none. A
    subagent's record counts for a shell above when it matches the shell's command and was kept before that shell started, unless
    its call has failed or was answered before then, either of which shows that shell is another call's. So a call still without a
    result counts, and so does one answered after the shell started, as a background call is at once. A record that names no call
    counts for `KEPT_S`."""
    above = processes_above()
    shells = [(started, wanted) for started, text in shells_above(above) if (wanted := asked_for(text))]
    if not shells:
        return ""
    kept = [held for root in record_roots(above) for where in (root / "shell").glob("*") for _, held in untaken(where)
            if held.get("agent")
            and (node is None or not held.get("board") or (node / "client" / str(held["board"])).is_dir())]
    for started, wanted in shells:
        matching = [held for held in kept if held.get("command") in wanted and held["at"] <= started + STARTS_AFTER_S]
        ended = results_of(matching)
        for number, held in enumerate(matching):
            result = ended[number]
            if not held.get("call"):
                if started - held["at"] <= KEPT_S:
                    return str(held["agent"])
            elif result is None or not (result[0] or (result[1] is not None and result[1] < started)):
                return str(held["agent"])
    return ""
