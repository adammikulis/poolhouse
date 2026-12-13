"""The one job record, its runs and its check; and starting a command that outlives the terminal.

A `Job` is one unit of work told apart only by its ``kind`` (docs/design-job-rename.md), stored at ``<home>/<id>/job.json``. Each
execution is a `Run` at ``<home>/<id>/runs/<n>.json`, `done`, `failed` or `stopped`; a `done` whose `Check` does not hold ends `failed`.
A retry, a resume and a review round are new runs of the same job (`begin`).

One runner: `launch` starts work in a process group of its own, `stop_group` ends it as one unit, `execute`, `conclude` and `stop_run`
keep a job's runs, `run_detached` runs one under a watcher that outlives the terminal and `wait_kind`, `stop_kind` and `describe` read
a kind back (``wait && next``). Until an agent and the cards runner move in (J5, J6), `detach` with a ``kind`` writes a pid file.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from poolhouse import disclaim, runtime, sentinel, win32
from poolhouse.files import read_json, versioned, write_json
from poolhouse.home import home, state
from poolhouse.lock import Busy, only_one
from poolhouse.log import say
from poolhouse.paths import source_checkout
from poolhouse.platform import (
    detached_kwargs,
    exit_said,
    is_windows,
    process_group_kwargs,
    stop_gently,
    stop_pid,
)


def home_dir() -> Path:
    """Where a record lives when a caller names no ``home`` of its own: ``<kind>.json``."""
    return state("jobs")

STOP_WAIT = 60.0
"""How long `stop` waits for the pid to end before saying it is still going."""

__all__ = [
    "OUTCOMES",
    "STOP_WAIT",
    "Check",
    "Detached",
    "Job",
    "KindRecord",
    "Run",
    "alive",
    "begin",
    "conclude",
    "describe",
    "detach",
    "ended",
    "execute",
    "finish",
    "group_of",
    "holding",
    "home_dir",
    "latest",
    "launch",
    "listed",
    "load",
    "module_command",
    "newest",
    "of_kind",
    "record",
    "recorded",
    "run_detached",
    "run_module",
    "running",
    "runs",
    "save",
    "standing",
    "start",
    "status",
    "stop",
    "stop_group",
    "stop_kind",
    "stop_run",
    "wait",
    "wait_kind",
    "watch",
]


@dataclass(frozen=True, slots=True)
class KindRecord:
    """The pid file one kind of long command keeps (``<kind>.json``): its pid, argv, log and start. An agent and the cards
    runner still write it; J5 and J6 move them onto `Job` and `Run` and delete this class with the functions that read it."""

    kind: str
    pid: int
    argv: tuple[str, ...] = field(default_factory=tuple)
    log: str = ""
    started: str = ""
    created: float = 0.0
    """When the process began (`started_at`): a pid is the recorded process only while it began then."""
    home: Path = field(default_factory=home_dir)

    def as_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "argv": list(self.argv), "log": self.log,
                "started": self.started, "created": self.created}


def _path(kind: str, home: Path | None) -> Path:
    return (home or home_dir()) / f"{kind}.json"


def _read(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def ended(pid: int) -> bool:
    """Whether ``pid`` is gone. A process this one started is reaped on the way: a child
    that has exited answers ``kill(pid, 0)`` until somebody collects it. Windows uses a
    process handle: signal zero there sends a console interrupt instead of probing."""
    if os.name == "nt":
        return not win32.process_alive(pid)
    try:
        collected, _ = os.waitpid(pid, os.WNOHANG)
    except (OSError, AttributeError, ValueError):
        collected = 0
    if collected:
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return True
    return False


def recorded(kind: str, *, home: Path | None = None) -> dict[str, Any]:
    """The record ``kind`` last wrote -- pid, argv, log, started -- or ``{}`` when there is
    none. Says nothing about whether the pid is still running; `alive` does that."""
    return _read(_path(kind, home))


def started_at(pid: int) -> float:
    """When the process ``pid`` began, in seconds since the epoch; 0.0 when there is no such process."""
    import psutil

    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return 0.0


def is_process(pid: int, started: float) -> bool:
    """Whether ``pid`` is the process that began at ``started``: a number a record holds is reused by another process once
    the first has ended, and nothing is signalled on a number alone."""
    return bool(pid and started) and abs(started_at(pid) - started) < 1.0


def alive(kind: str, *, home: Path | None = None) -> int:
    """The pid recorded for ``kind`` while that process is still running; 0 when there is none, or the
    recorded pid has ended or belongs to another process now."""
    record = _read(_path(kind, home))
    pid = int(record.get("pid") or 0)
    if not pid or ended(pid):
        return 0
    return pid if is_process(pid, float(record.get("created") or 0)) else 0


def record(kind: str, *, pid: int, argv: Sequence[str] = (), log: str = "", started: str = "",
          home: Path | None = None, refuse_if_alive: bool = True) -> KindRecord:
    """Write ``kind``'s record for a command already started (``pid``): what it was called
    with and where its log is.

    Refuses with `Busy` when a previous ``kind`` is still alive -- so a caller checks
    `alive` before spawning a second one and never overwrites a run still running. A caller
    whose own concurrency is handled elsewhere (the bench queues a second `--detach` behind
    a file lock rather than refusing it) passes ``refuse_if_alive=False``.
    """
    home = home or home_dir()
    if refuse_if_alive:
        running = alive(kind, home=home)
        if running:
            raise Busy(f"a {kind} job (pid {running}) is already running")
    home.mkdir(parents=True, exist_ok=True)
    written = KindRecord(kind=kind, pid=int(pid), argv=tuple(str(a) for a in argv), log=str(log),
                         started=started or time.strftime("%FT%T"), created=started_at(int(pid)), home=home)
    _path(kind, home).write_text(json.dumps(written.as_dict(), indent=1), encoding="utf-8")
    return written


VERSION = 1
"""The shape of `job.json` and of each run's file."""

OUTCOMES = ("done", "failed", "stopped")
"""How a run ends. A retry, a review round and a resume are each a new run, never a state of the job."""

CHECK_WALL = 600.0
"""How long a check command may run before it counts as not holding."""

UNFINISHED_S = CHECK_WALL + 10.0
"""How long a run whose process has ended may wait without an outcome (its check runs then) before a command that waits says it has none."""


@dataclass(frozen=True, slots=True)
class Check:
    """What must hold for a run to be `done`: a command that exits 0 or a file that exists (a test is a command)."""

    command: tuple[str, ...] = ()
    file: str = ""

    def __post_init__(self) -> None:
        if bool(self.command) == bool(self.file):
            raise ValueError("a check is either a command or a file, and only one of them")

    def as_dict(self) -> dict[str, Any]:
        return {"command": list(self.command)} if self.command else {"file": self.file}

    @classmethod
    def read(cls, found: Any) -> Check | None:
        if not isinstance(found, dict) or not (found.get("command") or found.get("file")):
            return None
        return cls(command=tuple(str(a) for a in found.get("command") or ()), file=str(found.get("file") or ""))

    def holds(self) -> tuple[bool, str]:
        """Whether it holds now, and when it does not, why."""
        if not self.command:
            exists = Path(self.file).exists()
            return exists, "" if exists else f"{self.file} does not exist"
        shown = " ".join(self.command)
        try:
            done = subprocess.run(list(self.command), stdin=subprocess.DEVNULL, capture_output=True, timeout=CHECK_WALL,
                                  env=sentinel.default().scrub_env(dict(os.environ)), check=False)
        except subprocess.TimeoutExpired:
            return False, f"`{shown}` did not end within {CHECK_WALL:.0f}s"
        except OSError as exc:
            return False, f"`{shown}` could not start: {exc}"
        return done.returncode == 0, "" if done.returncode == 0 else f"`{shown}` exit {done.returncode}"


def _new_id() -> str:
    return "job-" + secrets.token_hex(5)


def _now() -> str:
    return time.strftime("%FT%T")


@dataclass(frozen=True, slots=True)
class Job:
    """The one record of a unit of work: told apart from every other only by its ``kind``. It lives at
    ``<home>/<id>/job.json`` and its runs at ``<home>/<id>/runs/<n>.json``; a retry, a resume and a review round are runs of the
    same job. ``requester`` and ``claimant`` are set while it is posted to a board; ``steps`` are for jobs of kind `sequence`."""

    kind: str
    argv: tuple[str, ...] = ()
    steps: tuple[tuple[str, ...], ...] = ()
    device: str = ""
    schedule: str = ""
    check: Check | None = None
    requester: str = ""
    claimant: str = ""
    id: str = field(default_factory=_new_id)
    created: str = field(default_factory=_now)
    home: Path = field(default_factory=home_dir)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "argv": list(self.argv), "steps": [list(s) for s in self.steps],
                "device": self.device, "schedule": self.schedule, "check": self.check.as_dict() if self.check else None,
                "requester": self.requester, "claimant": self.claimant, "created": self.created}

    @classmethod
    def read(cls, found: dict[str, Any], home: Path) -> Job:
        return cls(kind=str(found["kind"]), argv=tuple(str(a) for a in found.get("argv") or ()),
                   steps=tuple(tuple(str(a) for a in s) for s in found.get("steps") or ()),
                   device=str(found.get("device") or ""), schedule=str(found.get("schedule") or ""),
                   check=Check.read(found.get("check")), requester=str(found.get("requester") or ""),
                   claimant=str(found.get("claimant") or ""), id=str(found["id"]), created=str(found.get("created") or ""),
                   home=home)


@dataclass(frozen=True, slots=True)
class Run:
    """One execution of a job. ``outcome`` is empty while it runs, then `OUTCOMES`; ``reason`` says why it was not `done`
    (an interruption, a check that did not hold, a start that did not happen)."""

    job: str
    number: int
    started: str
    ended: str = ""
    outcome: str = ""
    reason: str = ""
    pid: int = 0
    process_group: int = 0
    log: str = ""
    process_started: float = 0.0
    """When the process ``pid`` began (`started_at`); `stop_run` signals that number only while it still began then."""
    home: Path = field(default_factory=home_dir)

    def as_dict(self) -> dict[str, Any]:
        return {"job": self.job, "number": self.number, "started": self.started, "ended": self.ended,
                "outcome": self.outcome, "reason": self.reason, "pid": self.pid, "process_group": self.process_group,
                "log": self.log, "process_started": self.process_started}


def _folder(job_id: str, home: Path | None) -> Path:
    return (home or home_dir()) / job_id


def _run_path(job: Job | Run, number: int) -> Path:
    return _folder(job.id if isinstance(job, Job) else job.job, job.home) / "runs" / f"{number}.json"


def save(job: Job) -> Job:
    """Write ``job`` to its ``job.json`` (a claim or a changed schedule is a save of the changed job)."""
    write_json(_folder(job.id, job.home) / "job.json", versioned(job.as_dict(), VERSION))
    return job


def load(job_id: str, *, home: Path | None = None) -> Job:
    """The job ``job_id``; `FileNotFoundError` when there is none."""
    where = home or home_dir()
    found = read_json(_folder(job_id, where) / "job.json", None)
    if not isinstance(found, dict) or "kind" not in found:
        raise FileNotFoundError(f"no job {job_id} under {where}")
    return Job.read({**found, "id": job_id}, where)


def listed(*, home: Path | None = None) -> list[Job]:
    """Every job under ``home``, oldest first; a folder whose ``job.json`` cannot be read is not a job and is passed over."""
    where = home or home_dir()
    found = []
    for path in sorted(where.glob("*/job.json")) if where.exists() else []:
        with contextlib.suppress(FileNotFoundError, KeyError):
            found.append(load(path.parent.name, home=where))
    return sorted(found, key=lambda job: (job.created, job.id))


def _run_from(path: Path, job: Job) -> Run | None:
    found = read_json(path, None)
    if not isinstance(found, dict) or not path.stem.isdigit():
        return None
    return Run(job=job.id, number=int(path.stem), started=str(found.get("started") or ""), ended=str(found.get("ended") or ""),
               outcome=str(found.get("outcome") or ""), reason=str(found.get("reason") or ""),
               pid=int(found.get("pid") or 0), process_group=int(found.get("process_group") or 0),
               log=str(found.get("log") or ""), process_started=float(found.get("process_started") or 0), home=job.home)


def runs(job: Job) -> list[Run]:
    """Every run of ``job``, first to last."""
    folder = _folder(job.id, job.home) / "runs"
    found = [_run_from(path, job) for path in folder.glob("*.json")] if folder.exists() else []
    return sorted((run for run in found if run), key=lambda run: run.number)


def latest(job: Job) -> Run | None:
    """The run with the highest number, or None when the job has not run."""
    every = runs(job)
    return every[-1] if every else None


def standing(job: Job) -> str:
    """``queued`` before its first run, ``running`` while the latest has no outcome and its process lives (or is not a local
    process), ``unfinished`` when that process ended without an outcome being written (`begin` settles it), else the latest
    run's outcome."""
    last = latest(job)
    if last is None:
        return "queued"
    if last.outcome:
        return last.outcome
    return "unfinished" if last.pid and ended(last.pid) else "running"


def _write_run(run: Run) -> Run:
    write_json(_run_path(run, run.number), versioned(run.as_dict(), VERSION))
    return run


def _settle(job: Job) -> None:
    """The latest run, left open by a process that is gone, ends `failed` with the interruption as its reason; the next run resumes."""
    last = latest(job)
    if last and not last.outcome and last.pid and ended(last.pid):
        _write_run(replace(last, ended=_now(), outcome="failed",
                           reason=f"interruption: process {last.pid} ended without finishing the run"))


def _held(job: Job) -> Any:
    """The job's lock: starting and ending runs one at a time keeps run numbers and outcomes whole."""
    return only_one(_folder(job.id, job.home) / "job.lock", announce=lambda _text: None)


def _claim(job: Job) -> int:
    """The number of the next run, taken under the job's lock: an earlier run whose process is gone is first ended `failed`, its
    interruption as the reason; one still running raises `Busy`."""
    _settle(job)
    last = latest(job)
    if last and not last.outcome:
        raise Busy(f"job {job.id} run {last.number} is still running")
    return (last.number if last else 0) + 1


def begin(job: Job, *, pid: int = 0, process_group: int = 0, log: str = "") -> Run:
    """Record the next run of ``job`` (a first run, a retry, a resume or a review round alike) for work started elsewhere. ``pid`` 0
    is a run that is no local process; `execute` starts the work itself."""
    with _held(job):
        number = _claim(job)
        return _write_run(Run(job=job.id, number=number, started=_now(), pid=int(pid), process_group=int(process_group),
                              log=str(log), process_started=started_at(int(pid)) if pid else 0.0, home=job.home))


def finish(run: Run, outcome: str, reason: str = "") -> Run:
    """End ``run`` with ``outcome``. A run that says `done` while its job's check does not hold ends `failed`, the check's
    answer as the reason; any other outcome is recorded as given. A run ends once."""
    if outcome not in OUTCOMES:
        raise ValueError(f"{outcome!r} is not an outcome of a run: it is done, failed or stopped")
    job = load(run.job, home=run.home)
    with _held(job):
        current = _run_from(_run_path(run, run.number), job)
        if current is None or current.outcome:
            raise ValueError(f"run {run.number} of job {run.job} has already ended")
        if outcome == "done" and job.check:
            holds, why = job.check.holds()
            if not holds:
                outcome, reason = "failed", f"the check did not hold: {why}"
        return _write_run(replace(current, ended=_now(), outcome=outcome, reason=reason))


@dataclass(frozen=True, slots=True)
class Detached:
    """A command now running on its own: its pid, log, full command and start time."""

    pid: int
    log: Path
    command: tuple[str, ...]
    started: str
    process: subprocess.Popen | None = field(default=None, compare=False, repr=False)
    """The child's own handle, kept so a caller can see how it ended (`poolhouse.spawned`)."""


def _environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    """This process's environment, `PYTHONUNBUFFERED` set and no credential the sentinel quarantines left in."""
    return sentinel.default().scrub_env({**os.environ, "PYTHONUNBUFFERED": "1", **(extra or {})})


def launch(command: Sequence[str], *, log: Any, env: dict[str, str], header: Sequence[str] = (), hidden: bool = False,
           **popen: Any) -> subprocess.Popen:
    """The one place work is started: ``command`` in a process group of its own (a session on POSIX, `CREATE_NEW_PROCESS_GROUP` on
    Windows), standard input empty, standard output and error in ``log``, so stopping it (`stop_group`) reaches it and everything it
    started and nothing beside it. ``log`` is a path, opened for appending (a file made here is the owner's alone) after a
    ``header`` of lines, or a file already open. ``hidden`` gives a Windows child a console with no window, so closing the starter's
    does not end it (and Ctrl+Break cannot reach it); ``popen`` passes ``cwd``, ``pass_fds`` and the like on."""
    group = detached_kwargs() if hidden else process_group_kwargs()
    if not isinstance(log, (str, Path)):
        return subprocess.Popen(list(command), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env, **group, **popen)
    path = Path(log)
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as out:
        if header:
            out.write(("\n".join(header) + "\n").encode("utf-8"))
            out.flush()
        return subprocess.Popen(list(command), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, **group, **popen)


def group_of(pid: int) -> int:
    """The process group ``pid`` leads (on Windows, the group `launch` made for it, which is its own number), or 0 when it leads
    none, or is gone."""
    if not pid or ended(pid):
        return 0
    if is_windows():
        return pid
    try:
        return pid if os.getpgid(pid) == pid else 0
    except OSError:
        return 0


def _gone(target: Any) -> bool:
    return target.poll() is not None if hasattr(target, "poll") else ended(int(target))


def _until_gone(target: Any, seconds: float) -> bool:
    deadline = time.monotonic() + max(seconds, 0.0)
    while not _gone(target):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


def _tree(pid: int) -> list[Any]:
    """Windows only: the process ``pid`` and everything below it now, as handles that tell a process from a later one that has
    its number. A POSIX group needs no list: the group is the unit."""
    if not is_windows():
        return []
    import psutil

    try:
        leader = psutil.Process(pid)
        return [leader, *leader.children(recursive=True)]
    except psutil.Error:
        return []


def _sweep(pid: int, tree: list[Any], leads: bool) -> None:
    """End what the polite stop left: `SIGKILL` to the group on POSIX when ``pid`` led one when the stop began (a group with nothing
    left, or nothing but a process already ended, answers with an error that says so), to the process alone when it did not (a pid
    read from a record is never taken for a group it did not lead), the processes listed beforehand on Windows."""
    if not is_windows():
        with contextlib.suppress(ProcessLookupError, PermissionError):
            (os.killpg if leads else os.kill)(pid, signal.SIGKILL)
        return
    import psutil

    for each in tree:
        with contextlib.suppress(psutil.Error):
            each.kill()


def stop_group(target: Any, *, grace_s: float = STOP_WAIT) -> str:
    """End the process group ``target`` leads as one unit, nothing outside it: the leader is asked first the way a checkpointing loop
    can catch (`SIGTERM`; Ctrl+Break to the group on Windows) and given ``grace_s`` seconds to leave, then everything still in the
    group is killed, which includes what the leader started and did not wait for. ``target`` is a `Popen` this process started or
    a pid (a run another process started). Returns what the leader was sent, empty when it was already gone."""
    pid = int(getattr(target, "pid", target))
    leads = hasattr(target, "poll") or group_of(pid) == pid
    tree = _tree(pid)
    try:
        sent = stop_gently(target) if hasattr(target, "send_signal") else stop_pid(pid)
    except ProcessLookupError:
        sent = ""
    _until_gone(target, grace_s)
    _sweep(pid, tree, leads)
    _until_gone(target, 5.0)
    return sent


def _start(command: list[str], environment: dict[str, str], out: Any, disclaimed: bool) -> tuple[int, subprocess.Popen | None]:
    """Start ``command`` detached with its output in ``out``: its pid, and its handle unless it was started with its own
    responsibility (macOS, `poolhouse.disclaim`), which gives a pid only and starts it in the state root."""
    if disclaimed and disclaim.available():
        where = home()
        where.mkdir(parents=True, exist_ok=True)  # a process of its own never starts inside a folder macOS asks consent for
        return disclaim.spawn(command, environment, out.fileno(), cwd=where), None
    child = launch(command, log=out, env=environment, hidden=True)
    return child.pid, child


def start(command: Sequence[str], *, out: Any, disclaimed: bool = False) -> Detached:
    """Run exactly ``command`` owned by no terminal, its output going to the open file ``out`` (a caller whose own output is a
    log passes its own, so the child's lines follow its own); no record is kept."""
    pid, child = _start([str(a) for a in command], _environment(), out, disclaimed)
    return Detached(pid=pid, log=Path(), command=tuple(str(a) for a in command), started=time.strftime("%FT%T"), process=child)


def module_command(module: str, argv: Sequence[str], *, same_interpreter: bool = False, chosen: Any = None) -> list[str]:
    """The words of ``python -m module argv``: this process's own interpreter with ``same_interpreter`` (a source checkout's code
    on its path, any other isolated), else the selected runtime's."""
    if same_interpreter and getattr(sys, 'frozen', False):
        raise ValueError('This detached task needs a Python compute interpreter')
    if same_interpreter:
        python, options = sys.executable, ['-B', '-u', *([] if source_checkout() else ['-I'])]
    else:
        chosen = chosen if chosen is not None else runtime.available()
        python, options = (chosen.python, ['-I']) if chosen is not None else (runtime.python(), [])
    return [str(python), *options, "-m", module, *[str(a) for a in argv]]


def detach(module: str, argv: Sequence[str], *, log: Path, lines: Sequence[str] = (),
           kind: str = "", home: Path | None = None, same_interpreter: bool = False, disclaimed: bool = False) -> Detached:
    """Run ``python -m module argv`` owned by no terminal, its output appended to ``log``,
    whose header is its ``argv:`` and ``started:`` lines and then ``lines``.

    With a ``kind`` the run is recorded under ``home``, so `status`, `wait` and `stop`
    find it; without one the caller keeps whatever record it keeps. ``disclaimed`` makes a
    process macOS holds responsible for itself, not for the terminal or app that ran this.
    """
    started = time.strftime("%FT%T")
    rest = [str(a) for a in argv]
    source = source_checkout() if same_interpreter else None
    chosen = None if same_interpreter else runtime.available()
    command = module_command(module, rest, same_interpreter=same_interpreter, chosen=chosen)
    environment = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if chosen is not None or same_interpreter:
        environment = runtime.environment(environment)
    if same_interpreter:
        environment = {name: value for name, value in environment.items()
                       if not name.startswith(('PYTHON', 'DYLD_')) and name not in {'LD_PRELOAD', 'LD_AUDIT'}}
        if source:
            environment['PYTHONPATH'] = str(source / 'src')
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    head = [f"argv: {' '.join(rest)}", f"started: {started}", *lines]
    with log.open("ab") as out:
        out.write(("\n".join(head) + "\n").encode("utf-8"))
        out.flush()
        pid, child = _start(command, sentinel.default().scrub_env(environment), out, disclaimed)
    if kind:
        record(kind, pid=pid, argv=rest, log=str(log), started=started, home=home)
    return Detached(pid=pid, log=log, command=tuple(command), started=started, process=child)


def execute(job: Job, *, env: dict[str, str] | None = None, cwd: str | None = None, log: str | Path | None = None,
            lines: Sequence[str] = ()) -> tuple[Run, subprocess.Popen]:
    """Start the next run of ``job``: its ``argv`` in a process group of its own, its output in ``runs/<n>.log`` beside the run (or in
    ``log``, which a command that keeps its logs where its own reader looks names), after a header of its ``argv`` and start and then
    ``lines``, the run recording its pid, group and log. The caller waits for the process (`conclude`) or ends it (`stop_run`)."""
    if not job.argv:
        raise ValueError(f"job {job.id} has no argv to run")
    with _held(job):
        number = _claim(job)
        log = Path(log) if log else _folder(job.id, job.home) / "runs" / f"{number}.log"
        started = _now()
        child = launch(job.argv, log=log, env=_environment(env), cwd=cwd,
                       header=[f"argv: {' '.join(job.argv)}", f"started: {started}", *lines])
        run = Run(job=job.id, number=number, started=started, pid=child.pid, process_group=group_of(child.pid), log=str(log),
                  process_started=started_at(child.pid), home=job.home)
        return _write_run(run), child


def _current(run: Run) -> Run:
    job = load(run.job, home=run.home)
    return _run_from(_run_path(run, run.number), job) or run


def conclude(run: Run, child: subprocess.Popen) -> Run:
    """Wait for the process of ``run`` and end the run: `done` when it exits 0, otherwise `failed` with how it ended (a `done` whose
    job's check does not hold ends `failed` too, `finish`). A run `stop_run` ended first stays `stopped`."""
    code = child.wait()
    try:
        return finish(run, "done" if code == 0 else "failed", "" if code == 0 else exit_said(code))
    except ValueError:
        return _current(run)


def stop_run(run: Run, *, reason: str = "", grace_s: float = STOP_WAIT) -> Run:
    """End ``run`` `stopped` and its process group with it (`stop_group`): the outcome is written first, so the process that is
    waiting for the run (`conclude`) finds it ended and leaves it so. A run that has ended is returned as it is."""
    try:
        stopped = finish(run, "stopped", reason)
    except ValueError:
        return _current(run)
    if is_process(run.pid, run.process_started):
        stop_group(run.pid, grace_s=grace_s)
    return stopped


STARTS_S = 60.0
"""How long `run_detached` waits for the watcher to record the run it started."""
POLL_S = 0.25
"""How often a command that waits looks at the store again."""


def run_detached(job: Job, *, cwd: str | Path | None = None, log: str | Path | None = None, lines: Sequence[str] = (),
                 same_interpreter: bool = True) -> Run:
    """Start the next run of ``job`` under a watcher of its own (``python -m poolhouse.jobs ID``), which starts the argv in a process
    group (`execute`) and writes how the run ended (`conclude`), so the run outlives the terminal that started it and `stop_run` ends
    its group as one unit. The watcher runs on the interpreter the job's own command was made for (``same_interpreter``, as `module_command`
    takes it). Returns once the run is recorded; `RuntimeError` says why when it did not start."""
    before, where = len(runs(job)), _folder(job.id, job.home) / "watch.log"
    words = [job.id, "--cwd", str(cwd or Path.cwd()), *(["--log", str(log)] if log else []), *[w for line in lines for w in ("--line", line)]]
    watcher = detach(__name__, words, log=where, same_interpreter=same_interpreter)
    deadline = time.monotonic() + STARTS_S
    while len(runs(job)) <= before:
        gone = watcher.process.poll() is not None if watcher.process is not None else ended(watcher.pid)
        if gone or time.monotonic() > deadline:
            seen = where.read_text(encoding="utf-8", errors="replace")[-400:] if where.exists() else ""
            raise RuntimeError(f"{job.id} did not start{'' if gone else f' within {STARTS_S:.0f}s'}: {seen}")
        time.sleep(POLL_S / 5)
    return runs(job)[before]


def run_module(kind: str, module_and_argv: Sequence[str], *, log: str | Path | None = None, lines: Sequence[str] = (),
               same_interpreter: bool = True) -> Run:
    """Store a job of ``kind`` that runs ``python -m MODULE ARGV`` (the module and its arguments, in one sequence) and start its first
    run detached (`run_detached`)."""
    module, *argv = module_and_argv
    job = save(Job(kind=kind, argv=tuple(module_command(module, argv, same_interpreter=same_interpreter))))
    return run_detached(job, log=log, lines=lines, same_interpreter=same_interpreter)


def watch(argv: Sequence[str]) -> int:
    """The watcher `run_detached` starts, ``ID --cwd C [--log L] [--line X]...``: start the job's argv, wait for it and record how the
    run ended."""
    words = list(argv)
    given: dict[str, Any] = {"--cwd": None, "--log": None, "--line": []}
    for flag, value in zip(words[1::2], words[2::2], strict=True):
        if flag not in given:
            raise SystemExit(f"python -m poolhouse.jobs: {flag} is not a flag")
        if flag == "--line":
            given[flag].append(value)
        else:
            given[flag] = value
    run, child = execute(load(words[0]), cwd=given["--cwd"], log=given["--log"], lines=given["--line"])
    return 0 if conclude(run, child).outcome == "done" else 1


def of_kind(kind: str, *, home: Path | None = None) -> list[Job]:
    """The jobs of ``kind`` in the store, oldest first."""
    return [job for job in listed(home=home) if job.kind == kind]


def running(kind: str, *, home: Path | None = None) -> list[Run]:
    """The runs of jobs of ``kind`` that are running now (their process lives, no outcome yet), oldest first."""
    return [run for job in of_kind(kind, home=home) if standing(job) == "running" and (run := latest(job)) is not None]


def holding(kind: str, *, home: Path | None = None) -> list[Run]:
    """The latest run of each job of ``kind`` whose process still lives, whatever the run's outcome: a run `stopped` whose process is
    still folding what it read has not let go of what it holds (a store, a lock, the GPU) until the process has ended."""
    return [run for job in of_kind(kind, home=home) if (run := latest(job)) is not None and run.pid
            and is_process(run.pid, run.process_started) and not ended(run.pid)]


def newest(kind: str, *, home: Path | None = None) -> tuple[Job, Run] | None:
    """The job of ``kind`` whose latest run began last, with that run; None when no job of the kind has run."""
    ran = [(job, run) for job in of_kind(kind, home=home) if (run := latest(job)) is not None]
    return max(ran, key=lambda found: (found[1].started, found[1].number), default=None)


def wait_kind(kind: str, *, say: Callable[[str], None] = say, every: float = 60.0, home: Path | None = None) -> int:
    """Block until no process of a job of ``kind`` lives, saying so every ``every`` seconds, so the next command can follow it
    (``poolhouse job wait bench && next``). A run whose process has ended without an outcome is going only for `UNFINISHED_S` (its
    check runs then)."""
    live = holding(kind, home=home)
    if not live:
        say(f"no {kind} job is running")
        return 0
    pid, began, said, unfinished = live[-1].pid, time.monotonic(), 0.0, {}
    while True:
        standings = {job.id: standing(job) for job in of_kind(kind, home=home)}
        unfinished = {ident: unfinished.get(ident, time.monotonic()) for ident, now in standings.items() if now == "unfinished"}
        if not holding(kind, home=home) and not any(time.monotonic() - since < UNFINISHED_S for since in unfinished.values()):
            break
        time.sleep(min(every, 5.0) or 5.0)
        if time.monotonic() - began - said >= every:
            said = time.monotonic() - began
            say(f"  still running (pid {pid}) after {said / 60:.0f} min")
    say(f"the {kind} job (pid {pid}) has ended")
    return 0


def stop_kind(kind: str, *, say: Callable[[str], None] = say, wait: float = STOP_WAIT, home: Path | None = None) -> int:
    """End the running run of the newest job of ``kind`` and every process of its group (`stop_run`): asked first, killed when it has
    not gone within ``wait`` seconds. 1 when no job of the kind is running."""
    live = running(kind, home=home)
    if not live:
        say(f"no {kind} job is running")
        return 1
    run = live[-1]
    stop_run(run, reason=f"stopped: `poolhouse job stop {kind}`", grace_s=wait)
    if holding(kind, home=home):
        say(f"asked the {kind} job (pid {run.pid}) to stop; it had not ended after {wait:.0f}s")
        return 1
    say(f"stopped the {kind} job (pid {run.pid})")
    return 0


def describe(kind: str = "", *, say: Callable[[str], None] = say, home: Path | None = None) -> int:
    """One line per job of ``kind`` (every kind without it): its standing, since when its latest run began, and its log."""
    found = [job for job in listed(home=home) if not kind or job.kind == kind]
    if not found:
        say("no job is recorded")
        return 0
    for job in found:
        run = latest(job)
        said = standing(job) + (f" (pid {run.pid})" if run and run.pid and standing(job) == "running" else "")
        say(f"{job.kind} {job.id}: {said} since {run.started if run else job.created}")
        if job.argv:
            say(f"  argv: {' '.join(job.argv)}")
        if run and run.log:
            say(f"  log: {run.log}")
    return 0


def wait(kind: str, *, say: Callable[[str], None] = say, every: float = 60.0,
         home: Path | None = None) -> int:
    """Block until the ``kind`` job this machine records has ended, saying so every
    ``every`` seconds -- so the next command can follow it without a loop written by hand
    (``python -m poolhouse.bench wait && python -m poolhouse.bench report --profile``)."""
    pid = alive(kind, home=home)
    if not pid:
        say(f"no {kind} job is running")
        return 0
    waited = 0.0
    step = min(every, 5.0) or 5.0
    while alive(kind, home=home):
        time.sleep(step)
        waited += step
        if waited % every < step:
            say(f"  still running (pid {pid}) after {waited / 60:.0f} min")
    say(f"the {kind} job (pid {pid}) has ended")
    return 0


def stop(kind: str, *, say: Callable[[str], None] = say, wait: float = STOP_WAIT,
         home: Path | None = None) -> int:
    """End the recorded ``kind`` process and its process group (`stop_group`): asked first, killed when it has not gone within
    ``wait`` seconds. The record is removed once it has ended, or when the pid was already gone."""
    home = home or home_dir()
    path = _path(kind, home)
    pid = int(_read(path).get("pid") or 0)
    if not pid:
        say(f"no {kind} job is recorded")
        return 1
    if ended(pid) or not is_process(pid, float(_read(path).get("created") or 0)):
        say(f"the recorded {kind} job (pid {pid}) had already ended")
        path.unlink(missing_ok=True)
        return 1
    stop_group(pid, grace_s=wait)
    if not ended(pid):
        say(f"asked the {kind} job (pid {pid}) to stop; it had not ended after {wait:.0f}s -- "
            f"its record stays, and `alive` still says it is running")
        return 1
    path.unlink(missing_ok=True)
    say(f"stopped the {kind} job (pid {pid})")
    return 0


def status(*, say: Callable[[str], None] = say, home: Path | None = None, kind: str = "") -> int:
    """Every kind's record under ``home`` (only ``kind``'s with it): running or ended, since when, its log."""
    home = home or home_dir()
    records = sorted(home.glob(f"{kind or '*'}.json")) if home.exists() else []
    if not records:
        say("no job is recorded")
        return 0
    for path in records:
        kind = path.stem
        record = _read(path)
        pid = int(record.get("pid") or 0)
        running = bool(pid) and not ended(pid)
        said = f"running (pid {pid})" if running else (f"ended (pid {pid})" if pid else "unknown")
        say(f"{kind}: {said} since {record.get('started', '?')}")
        argv = " ".join(str(a) for a in (record.get("argv") or ()))
        if argv:
            say(f"  argv: {argv}")
        if record.get("log"):
            say(f"  log: {record['log']}")
    return 0



if __name__ == "__main__":  # pragma: no cover - the entry point is the watcher `run_detached` starts
    raise SystemExit(watch(sys.argv[1:]))
