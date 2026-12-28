"""Who a shell command runs as, set inside its shell, so that no hook changes a command's text.

The Bash hook records, for each Bash and Monitor call, who issued it. The line `loader` gives, which the session start hook writes into
the file Claude Code runs in every such shell before the command (`CLAUDE_ENV_FILE`), runs this file there with the shell's own text on
standard input: it finds the record of the command that shell is about to run and prints the lines that name its caller. A shell that
cannot be told apart from a subagent's names nobody, never the session that started the subagent. That line and the session's exports are
the hooks' block of the file, which each start replaces (`with_block`), so it never holds an earlier start's lines beside them.

A record holds a digest of the command, not its text, and names only: the lines a shell runs are made here, each value quoted, so a
record cannot put other code in a shell. A call refused after the hook ran leaves a record no shell takes; the transcript Claude Code
writes shows that its call is over. The records are read as `poolhouse.shellcalls` reads them. This runs in the shell of the command, so
it imports the standard library only, loads that file by path and is given the directory of the records.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import shlex
import sys
import time
from collections.abc import Iterator
from pathlib import Path


def shared():
    """`poolhouse.shellcalls` of the checkout this file sits in, loaded by path."""
    where = Path(__file__).resolve().parents[2] / "src" / "poolhouse" / "shellcalls.py"
    spec = importlib.util.spec_from_file_location("_poolhouse_shellcalls", where)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


calls = shared()

LEAD_SELECTORS = ("CLAUDE_CODE_SESSION_ID", "POOLHOUSE_SESSION_ID", "POOLHOUSE_SESSION_HARNESS", "CODEX_THREAD_ID")
"""How the harness names the session that started a subagent. The shell of a subagent inherits them; its lines take them out, so a command
that drops its own marker finds no identity to fall back on, and not the lead's."""

FORGOTTEN_S = 7 * 24 * 3600
"""How long a record no shell took stays at all."""

READ_ANEW = ("startup", "resume", "clear", "fork")
"""The sources of a session start after which Claude Code reads the shell environment file anew. A compacted session keeps what it read
before (seen with 2.1.332), so a line added then counts only once a shell has run it."""


def exports(native: str, name: str = "", board: str = "") -> str:
    """The lines that make a shell the subagent the board knows by ``native``, under ``name`` when the board gave it one."""
    lines = [f"export POOLHOUSE_SUBAGENT={shlex.quote(native)}", "unset POOLHOUSE_WORKSPACE_TOKEN",
             *(f"unset {selector}" for selector in LEAD_SELECTORS)]
    lines.append(f"export POOLHOUSE_WORKSPACE_AGENT={shlex.quote(name)}" if name else "unset POOLHOUSE_WORKSPACE_AGENT")
    if board:
        lines.append(f"export POOLHOUSE_BOARD={shlex.quote(board)}")
    return "; ".join(lines)


NOBODY = exports("unidentified")
"""The lines of a shell whose caller cannot be told: the board has no such subagent, so a workspace command is refused with that reason."""


def installed(root: Path, session: str) -> bool:
    """Whether the shells of ``session`` run the `loader` line, so that a record reaches its command: a shell has run it, or the
    session read it anew (`READ_ANEW`)."""
    return bool(session) and (calls.folder(root, session) / "installed").is_file()


def mark_installed(root: Path, session: str) -> None:
    where = calls.folder(root, session)
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    (where / "installed").touch(mode=0o600)


def asked(root: Path) -> str:
    """The part of the `loader` line after the interpreter: this file of this checkout, and the records under ``root``."""
    return f"-I {shlex.quote(str(Path(__file__).resolve()))} {shlex.quote(str(root.resolve()))}"


def holds_line(text: str, root: Path) -> bool:
    """Whether ``text``, a shell environment file, holds the `loader` line of this checkout for the records under ``root``, whichever
    interpreter runs it."""
    return f" {asked(root)}) " in text


LOADER = "loader"
"""The part of the hooks' block that names the caller."""

SESSION_EXPORTS = ("POOLHOUSE_SESSION_ID", "POOLHOUSE_SESSION_HARNESS", "POOLHOUSE_WORKSPACE_AGENT")
"""The names the session's own shells are given."""

EXPORTED = '[ -n "${POOLHOUSE_SUBAGENT-}" ] || export '
"""How each such export starts: it applies only in a shell no caller line has made a subagent's, wherever in the file that line stands."""


def session_export(name: str, value: str) -> str:
    return f"{EXPORTED}{name}={shlex.quote(value)}"


def part(line: str) -> str:
    """Which part of the hooks' block ``line`` of a shell environment file is, whatever checkout or interpreter wrote it: `LOADER`, the
    name a session export sets, or an empty string for anyone else's line."""
    if line.startswith("if [ -f ") and "_poolhouse_caller=" in line:
        return LOADER
    name = line.removeprefix(EXPORTED).partition("=")[0] if line.startswith(EXPORTED) else ""
    return name if name in SESSION_EXPORTS else ""


def lines_of(text: str) -> list[str]:
    return text.removesuffix("\n").split("\n") if text else []


def holds_block(text: str) -> bool:
    """Whether ``text``, a shell environment file, holds any line of the hooks' block."""
    return any(map(part, lines_of(text)))


def with_block(text: str, new: list[str]) -> str:
    """``text``, a shell environment file, with one block of the hooks' lines at its end: each of ``new`` replaces every earlier line
    of its part, of each other part the last line stays, and every line of anyone else stays where it is."""
    held = {part(line): line for line in (*lines_of(text), *new) if part(line)}
    block = [held[name] for name in (LOADER, *SESSION_EXPORTS) if name in held]
    return "".join(f"{line}\n" for line in (*(line for line in lines_of(text) if not part(line)), *block))


def owe_news(root: Path, session: str) -> None:
    """Note that the session itself is still to be told that its environment was given the line while it ran."""
    where = calls.folder(root, session)
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    (where / "untold").touch(mode=0o600)


def take_news(root: Path, session: str) -> bool:
    """Whether the session is still to be told (`owe_news`); only the first call after that note says so."""
    try:
        (calls.folder(root, session) / "untold").unlink()
    except FileNotFoundError:
        return False
    return True


SYSTEM_PYTHON = "/usr/bin/python3"
"""The last interpreter the line tries: the one macOS and Linux keep where no upgrade removes it."""


def pythons() -> list[str]:
    """The interpreters the line may run, each by the whole path it has when the line is written: nothing is looked up when a shell
    runs, so neither its PATH nor its folder names one. The writer's own, then the one it was made from, which an upgrade of the
    runtime leaves, then `SYSTEM_PYTHON`."""
    found = (sys.executable, getattr(sys, "_base_executable", ""), SYSTEM_PYTHON)
    return list(dict.fromkeys(each for each in found if Path(each).is_absolute()))


def loader(root: Path) -> str:
    """The one line that names the caller of each shell, for the records under ``root``.

    It picks its interpreter from `pythons` when the shell runs, since an upgrade may remove the one that wrote it (this file needs
    only the standard library). Only a run that succeeded and printed something answers: `main` prints before it can take a record, so
    a Python that printed nothing never ran it and the next is asked, and one that printed and failed may have taken the record, so
    none is. With no answer the shell names nobody and says so. A session whose files hold the line twice asks once: the answer stays
    in a shell variable named after this checkout and state folder."""
    program, question = str(Path(__file__).resolve()), asked(root)
    kept = f"_h{hashlib.sha256(question.encode()).hexdigest()[:8]}_poolhouse_caller"
    unrun = shlex.quote("poolhouse: no Python here could name the caller of this shell, so it has no workspace identity; "
                        "restart or clear the session.")
    gone = shlex.quote(f"poolhouse: {program} is missing, so a helper's command in this shell runs as the session that started it; "
                       "restart or clear the session.")
    ask = (f'_caller={shlex.quote(NOBODY)}; _ran=; for _python in {shlex.join(pythons())}; do [ -x "$_python" ] || continue; '
           f'if _said=$(printf %s "${{ZSH_EXECUTION_STRING-${{BASH_EXECUTION_STRING-}}}}" | "$_python" {question}) && [ -n "$_said" ]; then '
           '_caller=$_said; _ran=1; break; fi; [ -z "$_said" ] || break; done; '
           f'[ -n "$_ran" ] || printf \'%s\\n\' {unrun} >&2; printf %s "$_caller"')
    return (f'if [ -f {shlex.quote(program)} ]; then if [ -z "${{{kept}+held}}" ]; then {kept}=$({ask}); fi; eval "${kept}"; '
            f'elif [ -z "${{POOLHOUSE_SUBAGENT-}}" ]; then printf \'%s\\n\' {gone} >&2; fi')


def keep(path: Path, held: dict) -> None:
    """Write one record whole and private."""
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(held))
    temporary.chmod(0o600)
    temporary.replace(path)


def transcript_of(event: dict) -> str:
    """The file in which Claude Code writes the result of the call of the hook event ``event``: the session's transcript, or for a
    subagent the one it keeps beside it; an empty string when the event names none."""
    main, agent = str(event.get("transcript_path") or ""), str(event.get("agent_id") or "")
    if not main or not agent:
        return main
    return str(event.get("agent_transcript_path") or Path(main).with_suffix("") / "subagents" / f"agent-{agent}.jsonl")


def record(root: Path, session: str, event: dict, caller: tuple[str, str, str]) -> None:
    """Keep who issued the shell command of the hook event ``event``: ``caller`` is the harness id, board name and board of a subagent,
    all empty for the session itself. A part that is not text raises, since no shell could be named by it."""
    if not all(isinstance(part, str) for part in caller):
        raise TypeError("a caller is named by text")
    agent, name, board = caller
    where = calls.folder(root, session)
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    for old in where.glob("call-*.json"):
        with contextlib.suppress(FileNotFoundError):   # a shell took it just now
            if time.time() - old.stat().st_mtime > FORGOTTEN_S:
                calls.drop(old)
    transcript, start = transcript_of(event), 0
    if transcript:
        with contextlib.suppress(OSError, ValueError):   # not written yet: the result is looked for at its end
            start = Path(transcript).stat().st_size
    keep(where / f"call-{time.time_ns()}-{os.getpid()}.json",
         {"agent": agent, "name": name, "board": board, "command": calls.digest(str(event["tool_input"]["command"])),
          "cwd": str(event.get("cwd") or ""), "at": time.time(), "call": str(event.get("tool_use_id") or ""),
          "transcript": transcript, "from": start})


def nobody(why: str) -> str:
    """The lines of a shell that names nobody for the reason ``why``. Nothing is said when the shell starts: a command that needs no
    identity (`git`, what a person types with ``!``) is not spoken to, and a refused workspace command gives the reason."""
    return f"{NOBODY}; export POOLHOUSE_NO_IDENTITY={shlex.quote(why)}"


@contextlib.contextmanager
def locked(where: Path) -> Iterator[None]:
    """One shell of a session at a time reads its records and takes one."""
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (where / "lock").open("a+b") as held:
        if os.name == "nt":
            import msvcrt
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                held.seek(0)
                msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX)
            yield


def expired(held: dict) -> bool:
    return time.time() - held["at"] > calls.KEPT_S


def matching(where: Path, wanted: set[str]) -> list[tuple[Path, dict]]:
    """The records that match one of the digests ``wanted``. Where they leave the caller in doubt, those whose call is over are
    dropped first."""
    found = [(path, held) for path, held in calls.untaken(where) if held.get("command") in wanted]
    doubt = (len({held.get("agent") for _, held in found}) > 1
             or any(held.get("mixed") or expired(held) for _, held in found))
    return calls.still_to_run(found) if doubt else found


def helper_waits(where: Path) -> bool:
    """Whether a subagent's command is still waiting for its shell."""
    return bool(calls.still_to_run([(path, held) for path, held in calls.untaken(where) if held.get("agent") and not expired(held)]))


def taken(found: list[tuple[Path, dict]], cwd: str) -> str:
    """The lines for the shell that takes one of the records ``found``. Where two callers match, the newest is taken and the others
    are marked, so every shell of that overlap names nobody and none of them is given what is left of another's."""
    if len({held.get("agent") for _, held in found}) > 1:
        here = [(path, held) for path, held in found if os.path.realpath(str(held.get("cwd"))) == os.path.realpath(cwd)]
        found = here if len({held.get("agent") for _, held in here}) == 1 else found
    if len({held.get("agent") for _, held in found}) > 1 or any(held.get("mixed") for _, held in found):
        for path, held in found[:-1]:
            keep(path, {**held, "mixed": True})
        calls.drop(found[-1][0])
        return nobody("two callers issued this same command in this folder at once")
    path, held = found[0]
    calls.drop(path)
    agent = str(held.get("agent") or "")
    return exports(agent, str(held.get("name") or ""), str(held.get("board") or "")) if agent else ""


def resolve(root: Path, session: str, shell_text: str, cwd: str) -> str:
    """The lines that name the caller of the command in ``shell_text``: empty for the session itself, `NOBODY` when records of two callers
    match it, when a subagent's matching record is older than `shellcalls.KEPT_S`, or when none matches while a subagent's command is
    still waiting for its shell. Each shell takes one record."""
    where = calls.folder(root, session)
    with locked(where):
        found = matching(where, calls.asked_for(shell_text))
        late = [(path, held) for path, held in found if expired(held)]
        for path, _ in late:
            calls.drop(path)
        if any(held.get("agent") for _, held in late):
            return nobody("the record of its caller is older than an hour; run the command again")
        if found := [one for one in found if one not in late]:
            return taken(found, cwd)
        if helper_waits(where):
            return nobody("no record of its caller matches this command while a helper's command is waiting")
        return ""


def ran_here(root: Path, session: str) -> None:
    """Note that a shell of ``session`` runs the `loader` line. A shell that cannot write the note still gets its caller."""
    try:
        if not installed(root, session):
            mark_installed(root, session)
    except OSError as error:
        print(f"poolhouse: this shell could not note that it names its caller ({type(error).__name__})", file=sys.stderr)


def main(argv: list[str]) -> int:
    print(":", end="; ", flush=True)   # before a record can be taken: the `loader` line asks another Python only after silence
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    if session:
        print(resolve(Path(argv[0]), session, sys.stdin.read(), str(Path.cwd())))
        ran_here(Path(argv[0]), session)
    elif not os.environ.get("POOLHOUSE_SUBAGENT"):
        print("poolhouse: this shell names no Claude Code session, so a helper's command in it runs as the session that started it.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
