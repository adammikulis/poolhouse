"""The files a harness session downloaded, kept so that a later command that runs one asks.

`targets` reads a shell line for the files it would download, clone or copy from a downloaded file; `note` and `read`
keep them per session under the state root; `uses` finds the word of a line that runs one of them.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from poolhouse import home, secretpaths, shellprefix
from poolhouse.guard import execchain
from poolhouse.guard.shellscan import has_expansion, segments

__all__ = ["note", "read", "targets", "uses"]

MOST = 400
PER_CALL = 50
MOST_BYTES = 262144
"""The most a log may hold before it is cut to its newest `MOST` lines: a session that downloads without end does not grow a file without end."""
FOLDER = "harness-fetched"
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "ash"})
WRAPPERS = frozenset({"env", "sudo", "doas", "nohup", "time", "nice", "ionice", "timeout", "command", "exec", "stdbuf", "setsid", "xargs", "watch"})
COPIERS = frozenset({"cp", "mv", "install", "ln", "rsync"})
HARMLESS = execchain.READERS | execchain.NAME_ONLY | {"git", "cd", "pushd", "popd"}
MAX_DEPTH = 3


def _file(agent: str) -> Path:
    """The log of ``agent``: a readable form of its name and a digest of the whole name, so two names that fold to the same readable form (`a/b`
    and `a_b`) have two files."""
    return home.state(FOLDER, re.sub(r"[^A-Za-z0-9_.-]", "_", agent)[:48] + "-" + hashlib.sha256(agent.encode()).hexdigest()[:16] + ".log")


def read(agent: str) -> list[str]:
    """The paths the session ``agent`` downloaded, newest last; empty when there are none."""
    try:
        lines = _file(agent).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    return [line for line in lines[-MOST:] if line]


def note(agent: str, paths: Iterable[str]) -> None:
    """Add ``paths`` to what the session ``agent`` downloaded."""
    fresh = [p for p in dict.fromkeys(paths) if p and "\n" not in p][:PER_CALL]
    if not fresh:
        return
    target = _file(agent)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, ("\n".join(fresh) + "\n").encode("utf-8"))
        grown = os.fstat(fd).st_size > MOST_BYTES
    finally:
        os.close(fd)
    if grown:
        target.write_text("\n".join(read(agent)) + "\n", encoding="utf-8")


def _inner(argv: list[str]) -> tuple[list[str], str]:
    """``argv`` without the wrapper commands, their options and the variable assignments in front of the command, and the folder
    `env` or `sudo` runs it in ("" when it is not moved or that cannot be read)."""
    folder, rest = "", shellprefix.assignments(argv)[1]
    while rest and (name := Path(rest[0]).name.lower()) in WRAPPERS:
        if name in shellprefix.OPTIONS:
            started = shellprefix.unwrap(name, rest[1:])
            folder, rest = started.folder or folder, started.rest
            continue
        rest = rest[1:]
        while rest and (rest[0].startswith("-") or re.fullmatch(r"[0-9.]+[smhd]?", rest[0])):
            rest = rest[1:]
        rest = shellprefix.assignments(rest)[1]
    return rest, folder


def _absolute(word: str, base: str) -> str:
    path = home.expand(secretpaths.expanded(word))
    return os.path.normpath(path if path.is_absolute() else Path(base) / path)


def _taken(fetched: Sequence[str], word: str, base: str) -> bool:
    if not word or word.startswith("-") or has_expansion(word):
        return False
    full = _absolute(word, base)
    return any(full == f or full.startswith(f.rstrip("/") + "/") or f.startswith(full.rstrip("/") + "/") for f in fetched)


def _bodies(argv: list[str]) -> list[str]:
    """The text a shell is told to run with ``-c``."""
    if argv and Path(argv[0]).name.lower() in SHELLS:
        return [argv[i + 1] for i, a in enumerate(argv[:-1]) if re.fullmatch(r"-[a-z]*c", a)]
    return []


def _walk(line: str, depth: int = 0):
    """Each command of ``line`` and of the shell code it hands on: the segment, the command and the folder it is moved to."""
    parsed, _ = segments(line)
    for seg in parsed:
        argv, folder = _inner(list(seg.argv))
        if argv:
            yield seg, argv, folder
            if depth < MAX_DEPTH:
                for body in _bodies(argv):
                    yield from ((inner, words, at or folder) for inner, words, at in _walk(body, depth + 1))


def targets(line: str, roots: Sequence[str], cwd: str = "", fetched: Sequence[str] = ()) -> list[str]:
    """The absolute paths ``line`` would download, clone or copy from a downloaded file."""
    base = cwd or (roots[0] if roots else str(Path.cwd()))
    found: list[str] = []
    previous: list[str] = []
    for seg, argv, folder in _walk(line):
        name, args = Path(argv[0]).name.lower(), argv[1:]
        if name in ("cd", "pushd") and args:
            base = _absolute(args[0], base)
        at = _absolute(folder, base) if folder else base
        fetching = name in execchain.DOWNLOADERS or (seg.piped and previous[:1] and Path(previous[0]).name.lower() in execchain.DOWNLOADERS)
        found += [_absolute(d, at) for d in execchain.downloads(name, args)]
        if fetching:
            found += [_absolute(t, base) for _, t in seg.redirects if t and not t.startswith(("&", "/dev/"))]
        if name == "tee" and previous[:1] and Path(previous[0]).name.lower() in execchain.DOWNLOADERS:
            found += [_absolute(a, at) for a in args if not a.startswith("-")]
        if name == "git" and args[:1] == ["clone"]:
            words = [a for a in args[1:] if not a.startswith("-")]
            if words:
                found.append(_absolute(words[1] if len(words) > 1 else re.sub(r"\.git$", "", words[0].rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]), at))
        if name in COPIERS:
            words = [a for a in args if not a.startswith("-")]
            if len(words) > 1 and any(_taken([*fetched, *found], w, at) for w in words[:-1]):
                found.append(_absolute(words[-1], at))
        previous = argv
    return found


def uses(line: str, roots: Sequence[str], fetched: Sequence[str], cwd: str = "") -> str:
    """The first word of ``line`` that a command which runs files names and that the session downloaded, else empty."""
    if not fetched:
        return ""
    base = cwd or (roots[0] if roots else str(Path.cwd()))
    for seg, argv, folder in _walk(line):
        name = Path(argv[0]).name.lower()
        if name in ("cd", "pushd") and len(argv) > 1:
            base = _absolute(argv[1], base)
        if (name in HARMLESS and "/" not in argv[0]) or name in COPIERS:
            continue
        at = _absolute(folder, base) if folder else base
        # a redirect is opened by the shell, where it stands, before `env` moves
        for word, where in [*((word, at) for word in argv), *((target, base) for op, target in seg.redirects if op.startswith("<"))]:
            for piece in (word, *(word.split("=", 1)[1:] if word.startswith("--") else ())):
                if _taken(fetched, piece, where):
                    return Path(piece).name or piece
    return ""
