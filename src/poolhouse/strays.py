"""Processes that outlive what started them or the runtime they run: finding them, saying how to end them, and ending the ones that are safe to end.

Every process Poolhouse or a test starts has an owner and ends with it; this reads that rule off the process list (`procscan`):

* a node on temporary state whose owner, supervisor or state folder is gone (one that is only old is named);
* a process of an older runtime than the selected one (named);
* an orphan, old enough, that concrete evidence ties to a job with no record, temporary state nothing else uses, a coding session that has
  ended, a test run or a removed worktree (`_orphan`).

One that may be doing a job, serving somebody or belonging to a session that runs, or that started such a process, is named (`_kept`).
`scan` serves the daily check `no-stale-processes`, `runtime ensure` (`poolhouse.runtime_retire`) and `reap`, which the device's host runs.
"""

from __future__ import annotations

import contextlib
import math
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import cached_property, partial
from pathlib import Path

import psutil

from poolhouse import (
    caller,
    harness_files,
    home,
    leftovers,
    node_health,
    process_facts,
    procscan,
    runtime,
    runtime_age,
    runtime_store,
    schedule_record as record,
)
from poolhouse.log import say, warn

__all__ = ["ABANDONED_AFTER_S", "OWNER_FLAG", "QUIET_S", "REAP_AFTER_S", "STRAY_AFTER_S", "WORKING_AFTER_S", "Limits", "Stray", "descendants_alive",
           "host_refusal", "keep", "left_behind", "older_runtime", "owned_by", "reap", "scan", "stop"]

OWNER_FLAG = "--parent-pid"
"""The argument of a node supervisor that names the process which owns it (`poolhouse.node_supervise.supervise`)."""
STRAY_AFTER_S = 3600.0
WORKING_AFTER_S = 24 * 3600.0
REAP_AFTER_S = STRAY_AFTER_S
"""How long an orphan whose cause is gone (its job's record, its session, its state folder, its worktree) runs before it is stopped."""
ABANDONED_AFTER_S = 24 * 3600.0
"""The same where the cause only shows with time: a test's leftover, and temporary state nothing else uses."""
QUIET_S = 6 * 3600.0
"""A process that wrote to a file it holds open this recently is taken to be at work."""
REAP_EVERY_S = 3600.0
REAP_FIRST_S = 300.0
HOLD = ("-m", "poolhouse.schedule.cli", "hold")
SERVICES = ("poolhouse.node_launch", "poolhouse.schedule.cli", "poolhouse.serve.cli", "poolhouse.cli.daemon")
"""Programs of Poolhouse that only serve others: on temporary state that nothing uses they have no work of their own to lose."""
WORKTREES = "/.claude/worktrees/"
SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
HARNESS_VARIABLE = "CLAUDE_PID"
"""The process of the coding session that started a command; most commands carry it and not the session's identifier."""
GRACE_S = 10.0
"""How long a process asked to stop has to go before it is forced to."""
HOLDERS = (("poolhouse.schedule.cli", "poolhouse schedule cancel"), ("poolhouse.serve.cli", "poolhouse serve down"))
"""A job's and a lease's own process (``-m MODULE hold ID``), with the command that ends what it holds."""
HELPERS = ("multiprocessing.resource_tracker", "multiprocessing.forkserver")
"""What the interpreter starts for itself and ends with it: never something a test left running."""
SUPERVISOR = ("-m", "poolhouse.node_launch", "supervise")
Row = tuple[int, int, float, tuple[str, ...]]
"""A process as (pid, parent pid, start time in epoch seconds, command line)."""


@dataclass(frozen=True)
class Limits:
    """How long a process may run past its cause before it is a stray: a test's node, a process of an older runtime, one that is working and a
    job's or lease's own (`HOLDERS`)."""

    temporary_s: float = STRAY_AFTER_S
    older_s: float = STRAY_AFTER_S
    working_s: float = WORKING_AFTER_S
    held_s: float = math.inf


NOW = Limits(older_s=0.0, working_s=0.0, held_s=0.0)
"""Every process of an older runtime counts at once: what `runtime ensure` retires and `runtime status` lists (a test's node still gets its hour)."""


@dataclass(frozen=True)
class Stray:
    """One process that should not be running, why, and how to end it."""

    pid: int
    kind: str
    why: str
    ends: str
    argv: tuple[str, ...] = ()
    safe: bool = False
    """Whether `stop` may signal it: there is evidence that nothing wants it. One that is only old may be doing somebody's work and a service
    holds a store: both are named, never signalled."""
    working: bool = False
    """Whether it is part of work in progress, which ends by itself."""
    started: float = 0.0
    """When it started, which tells it from a later process that took its pid."""
    due: bool = False
    """Whether `reap` stops it: safe, an orphan and old enough."""

    def line(self) -> str:
        return f"pid {self.pid} ({self.kind}): {self.why}; end it with `{self.ends}`"


def rows() -> list[Row]:
    """Every readable process of this user but this one, as (pid, parent, start, command line)."""
    out = []
    for _proc, info in procscan.readable(["pid", "ppid", "create_time", "cmdline"]):
        argv = tuple(info.get("cmdline") or ())
        if argv and info["pid"] != os.getpid():
            out.append((int(info["pid"]), int(info.get("ppid") or 0), float(info["create_time"]), argv))
    return out


def _follows(argv: tuple[str, ...], words: tuple[str, ...]) -> bool:
    return any(argv[i : i + len(words)] == words for i in range(len(argv)))


def state_of(argv: tuple[str, ...]) -> Path | None:
    """The state folder of a node supervisor (``-m poolhouse.node_launch supervise --state DIR``) or a node (``poolhouse-node run --state DIR``)."""
    supervisor = _follows(argv, SUPERVISOR)
    node = len(argv) > 2 and Path(argv[0]).name.lower().startswith("poolhouse") and argv[1] == "run"
    if (supervisor or node) and "--state" in argv[:-1]:
        return Path(argv[argv.index("--state") + 1])
    return None


def owner_of(argv: tuple[str, ...]) -> int | None:
    """The process that owns the supervisor ``argv`` (its `--parent-pid`), or None when it names none."""
    if OWNER_FLAG in argv[:-1] and argv[argv.index(OWNER_FLAG) + 1].isdigit():
        return int(argv[argv.index(OWNER_FLAG) + 1]) or None
    return None


def _named_by(pid: int, state: Path) -> Path | None:
    """``state`` as the process ``pid`` names it: a relative folder is in its working directory, not ours; None when that cannot be read."""
    if state.is_absolute():
        return state
    try:
        return Path(psutil.Process(pid).cwd()) / state
    except procscan.UNREADABLE:
        return None


def _runs(pid: int, listed: set[int]) -> bool:
    """Whether the process ``pid`` is running: one whose command line cannot be read is not listed and runs all the same."""
    return pid in listed or psutil.pid_exists(pid)


def _held(argv: tuple[str, ...]) -> str:
    """The command that ends what the process holds, when it is a job's or a lease's own (`HOLDERS`); else empty."""
    for module, command in HOLDERS:
        words = ("-m", module, "hold")
        for i in range(len(argv) - len(words)):
            if argv[i : i + len(words)] == words:
                return f"{command} {argv[i + len(words)]}"
    return ""


def temporary_areas() -> tuple[Path, ...]:
    """The folders the operating system keeps temporary things in: where a test's or an experiment's state lives."""
    where = [tempfile.gettempdir(), *(each for each in ("/tmp", "/var/tmp") if Path(each).is_dir())]   # noqa: S108 -- the places a state is looked for
    return tuple({Path(os.path.realpath(each)) for each in where})


def is_temporary(path: Path) -> bool:
    where = Path(os.path.realpath(path))
    return any(where.is_relative_to(area) for area in temporary_areas())


def runtime_tree_of(argv: tuple[str, ...], trees: Iterable[Path]) -> Path | None:
    """The runtime tree the program of ``argv`` runs from, or None when it runs from none."""
    if not argv:
        return None
    program = os.path.normcase(argv[0])
    for tree in trees:
        if program.startswith(os.path.normcase(str(tree)) + os.sep):
            return tree
    return None


def older_runtime(argv: tuple[str, ...], prefix: Path) -> bool:
    """Whether the program of ``argv`` runs from a runtime tree other than ``prefix``."""
    tree = runtime_tree_of(argv, runtime_store.trees())
    return tree is not None and os.path.realpath(tree) != os.path.realpath(prefix)


def _age(now: float, started: float) -> str:
    seconds = max(now - started, 0)
    return f"{seconds / 86400:.1f} days" if seconds >= 86400 else f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


def _temporary_node(row: Row, live: set[int], now: float, after_s: float, default: Path) -> Stray | None:
    pid, parent, started, argv = row
    state = state_of(argv)
    state = None if state is None else _named_by(pid, state)
    if state is None or os.path.realpath(state) == os.path.realpath(default) or not is_temporary(state):
        return None
    supervisor = _follows(argv, SUPERVISOR)
    kind = "test supervisor" if supervisor else "test node"
    stop = f"kill {pid}"
    if (owner := owner_of(argv)) and not _runs(owner, live):
        return Stray(pid, kind, f"its owner, process {owner}, has exited", stop, argv, True)
    if not supervisor and (parent <= 1 or not _runs(parent, live)):
        return Stray(pid, kind, "its supervisor has gone, so nothing restarts it or ends it", stop, argv, True)
    if not state.exists():
        return Stray(pid, kind, f"its state folder {state} is gone", stop, argv, True)
    if now - started >= after_s:
        return Stray(pid, kind, f"it has run on temporary state {state} for {_age(now, started)}, longer than a test needs it", stop, argv)
    return None


def _how_to_end(pid: int, argv: tuple[str, ...]) -> str:
    """The command that ends a process of an older runtime by its own control; a service is replaced, never killed."""
    if "poolhouse.cli.daemon" in argv and "--port" in argv[:-1]:
        return "poolhouse runtime restart-host --port " + argv[argv.index("--port") + 1]
    if "poolhouse.node_launch" in argv or "broker" in argv:
        return "poolhouse runtime ensure"
    return f"kill {pid}"


class _Look:
    """One look at the processes: what each shows, read once, and how they hang together."""

    def __init__(self, listed: list[Row], now: float) -> None:
        self.listed, self.now = listed, now
        self.rows = {row[0]: row for row in listed}
        self.live = set(self.rows) | {os.getpid()}   # the list leaves this process out, which is alive
        self.own = leftovers.own()
        self._facts: dict[int, process_facts.Facts] = {}
        self._started: dict[int, list[int]] = {}
        for pid, parent, *_rest in listed:
            self._started.setdefault(parent, []).append(pid)
        self.explained: dict[int, Callable[[str], bool] | None] = {}
        """For each orphan found to be stopped, the files the evidence explains, which what it started may hold too."""
        self.unused: dict[int, Path] = {}
        """For each orphan to be stopped as left on temporary state nothing else uses, that state's folder."""

    def facts(self, pid: int) -> process_facts.Facts:
        return self._facts.setdefault(pid, process_facts.Facts(pid))

    def below(self, pid: int) -> list[int]:
        """The listed processes ``pid`` started, and theirs."""
        found: list[int] = []
        waiting = [pid]
        while waiting:
            for child in self._started.get(waiting.pop(), ()):
                if child != pid and child not in found:
                    found.append(child)
                    waiting.append(child)
        return found

    def hidden(self, pid: int) -> int:
        """A running process below ``pid``, by every process's parent, whose command line cannot be read: no listing has it, so no rule is
        read for it or for what it started. 0 when there is none; ``pid`` when its tree cannot be read."""
        try:
            below = psutil.Process(pid).children(recursive=True)
        except procscan.UNREADABLE:
            return pid
        return next((each.pid for each in below if each.pid not in self.rows and _unreadable(each)), 0)

    def adrift(self, row: Row) -> bool:
        """Whether what started it has ended: the owner a supervisor names, else its parent."""
        _pid, parent, _started, argv = row
        if _follows(argv, SUPERVISOR) and (owner := owner_of(argv)):
            return not _runs(owner, self.live)
        return parent <= 1 or not _runs(parent, self.live)

    @cached_property
    def _running(self) -> tuple[set[str] | None, frozenset[int]]:
        attached = [shown for row in self.listed if not self.adrift(row) and (shown := self.facts(row[0]).environment)]
        found = harness_files.live_sessions([home.expand(env["CLAUDE_CONFIG_DIR"]) for env in attached if env.get("CLAUDE_CONFIG_DIR")])
        if found is None:
            return None, frozenset()
        return set(found) | {env[SESSION_VARIABLE] for env in attached if env.get(SESSION_VARIABLE)}, frozenset(found.values())

    @property
    def sessions(self) -> set[str] | None:
        """The coding sessions that still run: by the harness's records, and those a process that still has its starter belongs to."""
        return self._running[0]

    @property
    def harnesses(self) -> frozenset[int]:
        """The processes the harness records as running sessions."""
        return self._running[1]

    def ended(self, session: str) -> bool:
        """Whether the session has ended; only one that names itself (`harness_files.SESSION`) can be shown to."""
        return bool(harness_files.SESSION.fullmatch(session)) and self.sessions is not None and session not in self.sessions


def _unreadable(process: psutil.Process) -> bool:
    """Whether a running process shows no command line; one that has ended or waits to be collected runs nothing."""
    try:
        return process.status() != psutil.STATUS_ZOMBIE and not process.cmdline()
    except psutil.NoSuchProcess:
        return False
    except procscan.UNREADABLE:
        return True


def _verdict(row: Row, why: str, *, stops: bool = False) -> Stray:
    """What an orphan is, stopped or only named."""
    pid, _parent, started, argv = row
    return Stray(pid, "orphan", why, f"kill {pid}", argv, stops, started=started, due=stops)


def _program(argv: tuple[str, ...]) -> str:
    """The program a command line runs, without its arguments, which may carry what is private."""
    return next((word for word in argv if word.startswith("poolhouse.")), Path(argv[0]).name if argv else "")


def _module(argv: tuple[str, ...]) -> str:
    """The module of Poolhouse's the command line runs (``-m poolhouse.X``), else empty."""
    return next((argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "-m" and argv[i + 1].startswith("poolhouse.")), "")


def _ours(argv: tuple[str, ...]) -> bool:
    """Whether it is Poolhouse's own program: a module of it, its node or its command."""
    return bool(_module(argv)) or any(Path(word).name.lower().startswith("poolhouse") for word in argv[:2])


def _broker(argv: tuple[str, ...]) -> bool:
    return _follows(argv, ("-m", "poolhouse.serve.cli", "broker"))


def _service(argv: tuple[str, ...]) -> bool:
    return _module(argv) in SERVICES or Path(argv[0]).name.lower().startswith("poolhouse-node")


def _helps(argv: tuple[str, ...]) -> bool:
    """Whether it only helps the process that started it, and ends with it."""
    return Path(argv[0]).name == "caffeinate" or any(helper in word for word in argv for helper in HELPERS)


def _state_root(argv: tuple[str, ...], facts: process_facts.Facts) -> Path | None:
    """The state a process of Poolhouse's is on: the folder it names (`state_of`), else its environment's state root; None when neither is shown."""
    if (state := state_of(argv)) is not None:
        return _named_by(facts.pid, state)
    shown = facts.environment or {}
    if named := shown.get(home.ROOT_ENV):
        return _named_by(facts.pid, home.expand(named))
    user = shown.get("HOME") or shown.get("USERPROFILE")
    return Path(user) / home.DEFAULT_NAME if user else None


def _devices_own(state: Path) -> bool:
    """Whether ``state`` is, or lies in, the device's own: the looking process's, the account's or the node's default."""
    where = Path(os.path.realpath(state))
    return any(where.is_relative_to(os.path.realpath(each)) for each in (home.home(), home.account_roots()[0], node_health.default_state()))


def _at_work(look: _Look, pid: int, *, expected: Callable[[str], bool] | None = None) -> str:
    """Why the process's files say it may be doing a job, "" when nothing does: one it holds open that ``expected`` does not cover, or one
    it holds open that was written within `QUIET_S`."""
    facts = look.facts(pid)
    if facts.files is None:
        return "the files it holds open cannot be read"
    if expected is not None and (other := next((path for path, _fd in facts.files if not expected(path)), "")):
        return f"it holds {other} open, a file of its own"
    for path, _fd in facts.files:
        with contextlib.suppress(OSError):
            if look.now - (wrote := Path(path).stat().st_mtime) < QUIET_S:
                return f"{path} was written {_age(look.now, wrote)} ago"
    return ""


def _in_a_session(pid: int, look: _Look, test: bool) -> str:
    """Why a coding session that runs may own the process, "" when nothing says so. What a ``test`` started is over with its test run."""
    if pid in look.harnesses:
        return "it is a coding session that runs"
    shown = {} if test else look.facts(pid).environment or {}
    if (harness := shown.get(HARNESS_VARIABLE, "")).isdigit() and _runs(int(harness), look.live):
        return f"the coding session that started it, process {harness}, still runs"
    if (session := shown.get(SESSION_VARIABLE)) and not look.ended(session):
        return "the coding session that started it may still run"
    return ""


def _serving(pid: int, look: _Look, *, ours: bool, listening: bool) -> str:
    """Why its connections keep a process, "" when they do not; with ``listening`` off, a port alone does not."""
    if (sockets := look.facts(pid).sockets) is None:
        return "its open connections cannot be read"
    if sockets.clients:
        return "a client is connected to it"
    if sockets.listens and listening:
        return "it listens for connections"
    if (sockets.calls or sockets.local) and not ours:   # what Poolhouse's own waits on is its broker or its node
        return "it has a connection open to another process"
    return ""


def _kept(row: Row, look: _Look, *, expected: Callable[[str], bool] | None = None, writes: bool = True, listening: bool = True) -> str:
    """The sparing rules, the same for an orphan and for each process it started: why this one is not stopped, "" when nothing keeps it.

    ``expected`` covers the files the evidence explains; ``writes`` is off where what a process writes is only its own log; ``listening`` is
    off where listening says nothing: whether it only uses a folder, a broker of state nothing uses, and a test's server."""
    pid, _parent, _started, argv = row
    # an argument of another's program that names a test's folder says nothing of who started it
    test = leftovers.from_a_test(argv if _ours(argv) else (), look.facts(pid).environment or {})
    if why := _in_a_session(pid, look, test) or _serving(pid, look, ours=_ours(argv), listening=listening and not test):
        return why
    return _at_work(look, pid, expected=expected) if writes else ""


def _judged(row: Row, look: _Look, why: str, *, expected: Callable[[str], bool] | None = None, **rules: bool) -> Stray:
    """An orphan that ``why`` makes a leftover: stopped, unless a sparing rule (`_kept`, with ``rules`` off as it says) keeps it."""
    if kept := _kept(row, look, expected=expected, **rules):
        return _verdict(row, f"{why}, but {kept}")
    look.explained[row[0]] = expected
    return _verdict(row, why, stops=True)


def _jobless(row: Row, state: Path, look: _Look) -> Stray | None:
    """A job's process whose job has no record: nothing it could do is left. A state folder that is not there says nothing unless it was a
    temporary one: the device's own may be on a volume that is not mounted."""
    pid, _parent, _started, argv = row
    job = next((argv[i + len(HOLD)] for i in range(len(argv) - len(HOLD)) if argv[i : i + len(HOLD)] == HOLD), "")
    if not record.ID.fullmatch(job) or not (state.is_dir() or is_temporary(state)) or not record.recordless(state / record.FOLDER / job):
        return None
    if running := [each for each in look.below(pid) if not _helps(look.rows[each][3])]:
        return _verdict(row, f"its job {job} has no record in {state}, but it still runs {len(running)} process(es)")
    return _judged(row, look, f"its job {job} has no record in {state}", writes=False)


def _base(state: Path) -> Path | None:
    """The temporary folder a state belongs to: ``state`` without the ``node`` and ``.poolhouse`` it ends in; None for a temporary area itself."""
    where = Path(os.path.realpath(state))
    while where.name in ("node", home.DEFAULT_NAME):
        where = where.parent
    return None if where in temporary_areas() else where


def _under(path: str | None, base: Path) -> bool:
    return bool(path) and Path(path).is_absolute() and Path(os.path.realpath(path)).is_relative_to(base)


def _uses(row: Row, base: Path, look: _Look) -> bool:
    """Whether a process's home, state root, working folder, command line or open files are in ``base``."""
    facts = look.facts(row[0])
    shown = facts.environment or {}
    named = [shown.get("HOME"), shown.get(home.ROOT_ENV), facts.cwd, *(word.rsplit("=", 1)[-1] for word in row[3])]
    return any(_under(each, base) for each in named) or any(_under(path, base) for path, _fd in facts.files or ())


def _abandons(row: Row, base: Path, look: _Look) -> bool:
    """Whether ``row`` is itself a process of Poolhouse's left on ``base``, with nothing at work in it, so that its use of it is no use."""
    pid, _parent, started, argv = row
    if not _ours(argv) or look.now - started < ABANDONED_AFTER_S or not look.adrift(row):
        return False
    state = _state_root(argv, look.facts(pid))
    return state is not None and _base(state) == base and not look.hidden(pid) and not any(
        _spared(look.rows[each], look, listening=False) for each in (pid, *look.below(pid)))


def _user_of(base: Path, pid: int, look: _Look) -> int:
    """A process that uses the folder ``base``, other than ``pid``, the others left there like it and what they started; 0 when none."""
    left = {each for row in look.listed if row[0] == pid or _abandons(row, base, look) for each in (row[0], *look.below(row[0]))}
    return next((row[0] for row in look.listed if row[0] not in left and _uses(row, base, look)), 0)


def _on_temporary(row: Row, state: Path, look: _Look) -> Stray | None:
    """A process of Poolhouse's on temporary state: a leftover once the folder that state belongs to is gone, or after `ABANDONED_AFTER_S`
    with nothing else using it."""
    pid, _parent, started, argv = row
    if (base := _base(state)) is None:
        return None
    if there := base.exists():
        if user := _user_of(base, pid, look):
            return _verdict(row, f"its temporary state {base} is in use by process {user}")
        if (session := harness_files.session_in(str(base))) and not look.ended(session):
            return _verdict(row, f"its temporary state {base} is in the folder of a session that still runs, or cannot be told to have ended")
        if look.now - started < ABANDONED_AFTER_S:
            return None
    why = f"it has run {_age(look.now, started)} on temporary state {state} that nothing else uses" if there else f"its folder {base} is gone"
    found = _judged(row, look, why, expected=partial(_under, base=base), writes=not _service(argv), listening=not _broker(argv))
    if found.due:
        look.unused[pid] = base
    return found


def _left_by_session(row: Row, heard: set[str], look: _Look) -> Stray | None:
    """A process whose output goes to the folders of the sessions ``heard``: a leftover once they have all ended, when it holds nothing but
    what the harness captured for them."""
    if look.sessions is None or not all(harness_files.SESSION.fullmatch(each) for each in heard):
        return _verdict(row, "its output goes to a coding session's folder, and whether that session runs cannot be told")
    if not all(look.ended(session) for session in heard):
        return None

    def captured(path: str) -> bool:
        return harness_files.task_output(path) and look.ended(harness_files.session_in(path))

    return _judged(row, look, "its coding session has ended", expected=captured)


def _left_by_test(row: Row, look: _Look) -> Stray | None:
    """What a test started and its run did not end, once it has been quiet for `ABANDONED_AFTER_S`."""
    pid, _parent, started, argv = row
    if look.now - started < ABANDONED_AFTER_S or not leftovers.from_a_test(argv, look.facts(pid).environment or {}):
        return None
    return _judged(row, look, "a test started it and that test run has ended")


def _left_in_removed_tree(row: Row, look: _Look) -> Stray | None:
    """A process that works in a coding agent's worktree which has been removed."""
    cwd = (look.facts(row[0]).cwd or "").replace(os.sep, "/")
    above, found, below = cwd.partition(WORKTREES)
    tree = above + found + below.split("/")[0]
    if not found or Path(tree).is_dir():
        return None

    def inside(path: str) -> bool:
        return path.replace(os.sep, "/").startswith(tree + "/")

    return _judged(row, look, f"the worktree it works in, {tree}, was removed", expected=inside)


def _orphan(row: Row, look: _Look) -> Stray | None:
    """What makes an orphan older than `REAP_AFTER_S` this account's leftover, if anything does. Age alone never does."""
    pid, _parent, started, argv = row
    if look.now - started < REAP_AFTER_S or pid in look.own or not look.adrift(row) or not look.facts(pid).mine:
        return None
    if _ours(argv):
        if (state := _state_root(argv, look.facts(pid))) is None:
            return None
        if found := _jobless(row, state, look):
            return found
        if not is_temporary(state) or _devices_own(state):   # the device's own node, host, broker, leases and jobs
            return None
        if found := _on_temporary(row, state, look):
            return found
    spoken = (harness_files.session_in(path) for path, fd in look.facts(pid).files or () if fd in (1, 2))
    if heard := {session for session in spoken if session}:
        return _left_by_session(row, heard, look)
    return _left_by_test(row, look) or _left_in_removed_tree(row, look)


def _spared(row: Row, look: _Look, *, expected: Callable[[str], bool] | None = None, listening: bool = True) -> str:
    """Why a process is not stopped along with the orphan that started it, "" when it may be: every sparing rule, read as for the orphan."""
    pid, _parent, _started, argv = row
    if _ours(argv) and ((state := _state_root(argv, look.facts(pid))) is None or not is_temporary(state) or _devices_own(state)):
        return "it is Poolhouse's own on this device's state"
    return _kept(row, look, expected=expected, writes=not (_service(argv) or _helps(argv)), listening=listening)


def _broker_of(row: Row, base: Path | None, look: _Look) -> bool:
    """Whether ``row`` is a broker of the temporary state ``base`` that nothing else uses, which listens for nobody."""
    if base is None or not _broker(row[3]):
        return False
    state = _state_root(row[3], look.facts(row[0]))
    return state is not None and _base(state) == base


def _below_kept(pid: int, look: _Look) -> str:
    """Why what the due orphan ``pid`` started keeps the whole tree, "" when it all may be stopped."""
    if unread := look.hidden(pid):
        return f"what process {unread} below it runs cannot be read"
    expected, unused = look.explained.get(pid), look.unused.get(pid)
    for row in (look.rows[each] for each in look.below(pid)):
        if why := _spared(row, look, expected=expected, listening=not _broker_of(row, unused, look)):
            return f"a process it started is at work: {why}"
    return ""


def _with_what_they_started(found: dict[int, Stray], look: _Look) -> None:
    """Stop each due orphan together with what it started, or only name all of it when one of those is kept."""
    for pid in [each.pid for each in found.values() if each.due]:
        if not (root := found[pid]).due:   # named already, with what started it
            continue
        below = [look.rows[each] for each in look.below(pid)]
        if why := _below_kept(pid, look):
            found[pid] = replace(root, safe=False, due=False, why=f"{root.why}, but {why}")
            for row in below:
                if each := found.get(row[0]):
                    found[row[0]] = replace(each, safe=False, due=False)
        else:
            for row in below:
                found[row[0]] = _verdict(row, f"process {pid} started it, and that one is stopped: {root.why}", stops=True)


def _left_node(row: Row, node: Stray, look: _Look) -> Stray:
    """A node or supervisor on temporary state whose cause is gone, kept by the same rules; what a supervisor or a test's node writes is its
    log. One of another account is never signalled, whatever it shows (`stop`)."""
    pid, _parent, started, argv = row
    logs = _follows(argv, SUPERVISOR) or leftovers.from_a_test(argv, look.facts(pid).environment or {})
    if look.facts(pid).mine and (kept := _kept(row, look, writes=not logs)):
        return replace(node, safe=False, why=f"{node.why}, but {kept}")
    return replace(node, due=look.now - started >= REAP_AFTER_S and pid not in look.own and look.adrift(row))


def _older(row: Row, listed: list[Row], known: tuple[list[Path], Path | None, float], now: float, limits: Limits) -> Stray | None:
    pid, parent, started, argv = row
    trees, prefix, verified = known
    tree = runtime_tree_of(argv, trees)
    if tree is None or prefix is None or os.path.realpath(tree) == os.path.realpath(prefix) or verified <= 0:
        return None
    held = _held(argv)
    working = bool(held) or (parent > 1 and any(each[0] == parent for each in listed)) or any(each[1] == pid for each in listed)
    if now - verified < (limits.held_s if held else limits.working_s if working else limits.older_s):
        return None
    return Stray(pid, "older runtime", f"{_program(argv)} began {_age(now, started)} ago on runtime {tree.parent.name[:7]}, and the selected runtime "
                 f"{prefix.parent.name[:7]} was verified {_age(now, verified)} ago", held or _how_to_end(pid, argv), argv, working=working)


def scan(*, procs: list[Row] | None = None, now: float | None = None, limits: Limits | None = None, prefix: Path | None = None,
         trees: list[Path] | None = None) -> list[Stray]:
    """Every process that should not be running (see the module), oldest first. ``procs`` limits it to those processes."""
    listed = rows() if procs is None else procs
    now, limits = time.time() if now is None else now, limits or Limits()
    default = node_health.default_state()   # the device's own node, which is nobody's leftover
    prefix = prefix if prefix is not None else runtime.selection_prefix()
    known = (runtime_store.trees() if trees is None else trees, prefix, runtime_age.verified_at(prefix) if prefix is not None else 0.0)
    look = _Look(listed, now)
    found: dict[int, Stray] = {}
    for row in sorted(listed, key=lambda one: one[2]):
        node = _temporary_node(row, look.live, now, limits.temporary_s, default)
        stray = _left_node(row, node, look) if node and node.safe else _orphan(row, look) or node or _older(row, listed, known, now, limits)
        if stray:
            found[row[0]] = replace(stray, started=row[2])
    _with_what_they_started(found, look)
    return sorted(found.values(), key=lambda each: each.started)   # oldest first: what started another is stopped before it


def stop(strays: Iterable[Stray], *, grace_s: float = GRACE_S) -> list[Stray]:
    """Ask each stray that is safe to stop to go, and force the ones that do not within ``grace_s``; the ones signalled, each audited."""
    signalled: list[tuple[Stray, psutil.Process]] = []
    for stray in strays:
        if not stray.safe:
            continue
        try:
            process = psutil.Process(stray.pid)
            if tuple(process.cmdline()) != stray.argv or not process_facts.mine(process):
                continue
            if stray.started and abs(process.create_time() - stray.started) > 1.0:   # the pid was taken by another process since the scan
                continue
            process.terminate()
        except procscan.UNREADABLE:
            continue
        signalled.append((stray, process))
        with contextlib.suppress(OSError):   # a log that takes no write does not leave the process running
            caller.record("process.reap", pid=stray.pid, program=_program(stray.argv), why=stray.why)
    _gone, alive = psutil.wait_procs([process for _stray, process in signalled], timeout=grace_s)
    for process in alive:
        try:
            process.kill()
        except procscan.UNREADABLE:
            continue
    psutil.wait_procs(alive, timeout=grace_s)
    return [stray for stray, _process in signalled]


def reap(*, procs: list[Row] | None = None, now: float | None = None) -> list[Stray]:
    """Stop each leftover that is due (`Stray.due`); the ones signalled."""
    return stop([each for each in scan(procs=procs, now=now) if each.due])


def host_refusal() -> str:
    """Why this process may not stop leftovers on a schedule, "" when it may: only the host of the device's own state does."""
    if home.under_test() or any(name in os.environ for name in leftovers.VARIABLES):
        return "this is a test run"
    if is_temporary(home.home()):
        return f"its state {home.home()} is temporary, a test's or an experiment's"
    return ""


def keep(every: float = REAP_EVERY_S, rounds: int = 0, *, first: float = REAP_FIRST_S, run: Callable[[], list[Stray]] | None = None,
         refused: Callable[[], str] = host_refusal) -> threading.Thread:
    """Start, from the device's own long-lived host, a thread that runs `reap` after ``first`` seconds and then every ``every`` (``rounds``
    times, or while the host runs when 0). It needs no session, no job and no graphics device."""
    def loop() -> None:
        time.sleep(first)
        seen, said = 0, ""
        while not rounds or seen < rounds:
            seen += 1
            if why := refused():
                if why != said:
                    say(f"leftover processes are not stopped by this host: {why}")
                said = why
            else:
                try:
                    for each in (run or reap)():
                        say(f"stopped a leftover process, pid {each.pid}: {each.why}")
                except (OSError, ValueError, RuntimeError, psutil.Error) as why:
                    warn(f"leftover processes could not be looked for: {why}")
            time.sleep(every)

    thread = threading.Thread(target=loop, daemon=True, name="strays")
    thread.start()
    return thread


def descendants_alive(pid: int | None = None) -> list[psutil.Process]:
    """The processes below ``pid`` (this one by default) that are still running."""
    try:
        return [each for each in psutil.Process(pid).children(recursive=True) if each.status() != psutil.STATUS_ZOMBIE]
    except procscan.UNREADABLE:
        return []


def owned_by(owner: int, *, procs: list[Row] | None = None) -> list[Row]:
    """The node supervisors whose owner (`--parent-pid`) is ``owner``, and the nodes of their state folders."""
    listed = rows() if procs is None else procs
    states = {os.path.realpath(state) for _pid, _parent, _started, argv in listed
              if owner_of(argv) == owner and _follows(argv, SUPERVISOR) and (state := state_of(argv)) is not None}
    return [row for row in listed if (state := state_of(row[3])) is not None and os.path.realpath(state) in states]


def _helper(process: psutil.Process) -> bool:
    try:
        return any(helper in word for word in process.cmdline() for helper in HELPERS)
    except procscan.UNREADABLE:
        return False


def left_behind(owner: int, *, grace_s: float = GRACE_S) -> list[str]:
    """Stop what the process ``owner``, a test run that is ending, started and did not end, and say what each was (`procscan.process_line`): the
    processes still running below it, and the node supervisors it owns (`--parent-pid`) with their nodes. One already on its way out is waited
    for."""
    found = {each.pid: each for each in descendants_alive(owner)}
    for row in owned_by(owner):
        try:
            found.setdefault(row[0], psutil.Process(row[0]))
        except procscan.UNREADABLE:
            continue
    _gone, running = psutil.wait_procs([each for each in found.values() if not _helper(each)], timeout=procscan.SETTLE_S)
    said = []
    for each in running:
        try:
            said.append(procscan.process_line(each))
            each.terminate()
        except procscan.UNREADABLE:
            continue
    _gone, alive = psutil.wait_procs(running, timeout=grace_s)
    for each in alive:
        with contextlib.suppress(*procscan.UNREADABLE):
            each.kill()
    return said
