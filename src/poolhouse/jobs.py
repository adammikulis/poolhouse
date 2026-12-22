"""The one job record, its runs and its check; and starting a command that outlives the terminal.

A `Job` is one unit of work told apart only by its ``kind`` (docs/design-job-rename.md), stored at ``<home>/<id>/job.json``. Each
execution is a `Run` at ``<home>/<id>/runs/<n>.json`, `done`, `failed` or `stopped`; a `done` whose `Check` does not hold ends `failed`.
A retry, a resume and a review round are new runs of the same job (`begin`); a time that passed without a start is one too
(`never_ran`).

One runner: `launch` starts work in a process group of its own, `stop_group` ends it as one unit, `execute`, `conclude` and `stop_run`
keep a job's runs, `play` runs a job of any kind (a `sequence` one `Step` after another, a `check` as its check alone), `run_detached` runs
one under a watcher that outlives the terminal and `wait_kind`, `stop_kind` and `describe` read a kind back (``wait && next``).
"""

from __future__ import annotations

import contextlib
import os
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from poolhouse import disclaim, procscan, runtime, sentinel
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
    """Where the jobs live when a caller names no ``home`` of its own: ``<id>/job.json``."""
    return state("jobs")

STOP_WAIT = 60.0
"""How long `stop_group` and `stop_run` wait for a process to end before killing it."""

__all__ = [
    "KINDS",
    "OUTCOMES",
    "STOP_WAIT",
    "Check",
    "Detached",
    "Job",
    "Run",
    "Step",
    "begin",
    "begin_step",
    "conclude",
    "describe",
    "detach",
    "end_step",
    "epoch",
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
    "never_ran",
    "newest",
    "of_kind",
    "play",
    "record_process",
    "run_detached",
    "run_module",
    "running",
    "runs",
    "save",
    "set_phase",
    "stamp",
    "standing",
    "start",
    "stop_group",
    "stop_kind",
    "stop_run",
    "wait_kind",
    "watch",
    "write_run",
]


VERSION = 1
"""The shape of `job.json` and of each run's file."""

OUTCOMES = ("done", "failed", "stopped")
"""How a run ends. A retry, a review round and a resume are each a new run, never a state of the job."""

KINDS = ("command", "bench", "ingest", "train", "agent", "test", "setup", "check", "sequence", "studio")
"""The one field that tells jobs apart (docs/glossary.md, **kind**). A schedule, a device or a model is a property of a job, never a kind."""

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


def stamp(seconds: float) -> str:
    """``seconds`` since the epoch as a local time stamp with its offset from UTC and microseconds, the form `epoch` reads back: the
    offset tells the two passes through an hour a clock repeats apart (a runner that orders by when work arrived needs finer than the
    second `_now` has)."""
    return datetime.fromtimestamp(seconds, UTC).astimezone().isoformat(timespec="microseconds")


def epoch(text: str) -> float:
    """Seconds since the epoch of a time stamp of a job or a run, with or without microseconds; 0.0 for none or one not read."""
    try:
        return datetime.fromisoformat(text).timestamp() if text else 0.0
    except ValueError:
        return 0.0


@dataclass(frozen=True, slots=True)
class Job:
    """The one record of a unit of work: told apart from every other only by its ``kind``. It lives at
    ``<home>/<id>/job.json`` and its runs at ``<home>/<id>/runs/<n>.json``; a retry, a resume and a review round are runs of the
    same job. ``requester`` and ``claimant`` are set while it is posted to a board (or, for a job another device asked this one to run,
    the device that asked); ``steps`` are for jobs of kind `sequence`. ``name`` is what it is called to a person, ``cwd`` and ``env``
    where and with what it runs, and ``confined`` that it runs only in a box (another device's work, never started without one)."""

    kind: str
    argv: tuple[str, ...] = ()
    steps: tuple[tuple[str, ...], ...] = ()
    device: str = ""
    schedule: str = ""
    check: Check | None = None
    requester: str = ""
    claimant: str = ""
    name: str = ""
    cwd: str = ""
    env: dict[str, str] = field(default_factory=dict)
    confined: bool = False
    id: str = field(default_factory=_new_id)
    created: str = field(default_factory=_now)
    home: Path = field(default_factory=home_dir)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "argv": list(self.argv), "steps": [list(s) for s in self.steps],
                "device": self.device, "schedule": self.schedule, "check": self.check.as_dict() if self.check else None,
                "requester": self.requester, "claimant": self.claimant, "name": self.name, "cwd": self.cwd,
                "env": dict(self.env), "confined": self.confined, "created": self.created}

    @classmethod
    def read(cls, found: dict[str, Any], home: Path) -> Job:
        env = found.get("env")
        return cls(kind=str(found["kind"]), argv=tuple(str(a) for a in found.get("argv") or ()),
                   steps=tuple(tuple(str(a) for a in s) for s in found.get("steps") or ()),
                   device=str(found.get("device") or ""), schedule=str(found.get("schedule") or ""),
                   check=Check.read(found.get("check")), requester=str(found.get("requester") or ""),
                   claimant=str(found.get("claimant") or ""), name=str(found.get("name") or ""), cwd=str(found.get("cwd") or ""),
                   env={str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {},
                   confined=found.get("confined") is True, id=str(found["id"]), created=str(found.get("created") or ""), home=home)


@dataclass(frozen=True, slots=True)
class Step:
    """One part of one run of a job of kind `sequence` or `setup`: its name, when it began and ended and how it ended, with the outcomes
    of a run (`OUTCOMES`). A step is no job and has no record of its own: it is kept in its run's file."""

    name: str
    started: str = ""
    ended: str = ""
    outcome: str = ""
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "started": self.started, "ended": self.ended, "outcome": self.outcome, "reason": self.reason}

    @classmethod
    def read(cls, found: Any) -> Step | None:
        if not isinstance(found, dict) or not found.get("name"):
            return None
        return cls(name=str(found["name"]), started=str(found.get("started") or ""), ended=str(found.get("ended") or ""),
                   outcome=str(found.get("outcome") or ""), reason=str(found.get("reason") or ""))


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
    steps: tuple[Step, ...] = ()
    """The parts this run has begun, in order: those of a job of kind `sequence` or `setup`."""
    returncode: int | None = None
    """How the process exited, when it was waited for or its exit was recorded."""
    capacity_held: bool = False
    """That the run's process may still hold the device and nothing can say it does not (an owner that cannot be verified)."""
    phase: str = ""
    """What a run with no outcome does now (`set_phase`): one with no process yet waits for it, ``launching`` (a runner is about to start it) or
    ``preparing`` (another process will); an agent's run is ``queued``, ``loading``, ``working`` or ``asking``."""
    due: float = 0.0
    """When the run was to start, for a job with a schedule; 0 for any other."""
    home: Path = field(default_factory=home_dir)

    def as_dict(self) -> dict[str, Any]:
        return {"job": self.job, "number": self.number, "started": self.started, "ended": self.ended,
                "outcome": self.outcome, "reason": self.reason, "pid": self.pid, "process_group": self.process_group,
                "log": self.log, "process_started": self.process_started, "steps": [step.as_dict() for step in self.steps],
                "returncode": self.returncode, "capacity_held": self.capacity_held, "phase": self.phase, "due": self.due}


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
               log=str(found.get("log") or ""), process_started=float(found.get("process_started") or 0),
               steps=tuple(step for each in found.get("steps") or () if (step := Step.read(each))),
               returncode=found["returncode"] if type(found.get("returncode")) is int else None,
               capacity_held=found.get("capacity_held") is True, phase=str(found.get("phase") or ""), due=float(found.get("due") or 0),
               home=job.home)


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
    return "unfinished" if last.pid and not procscan.alive(last.pid, last.process_started or None, reap=True) else "running"


def write_run(run: Run) -> Run:
    """Write ``run`` to its file as it is now: a runner that keeps its own runs' changes (the daemon's) saves them with this."""
    write_json(_run_path(run, run.number), versioned(run.as_dict(), VERSION))
    return run


def _settle(job: Job) -> None:
    """The latest run, left open by a process that is gone, ends `failed` with the interruption as its reason; the next run resumes."""
    last = latest(job)
    if last and not last.outcome and last.pid and not procscan.alive(last.pid, last.process_started or None, reap=True):
        write_run(replace(last, ended=_at(), outcome="failed",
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


def _at(now: float = 0.0) -> str:
    """The time stamp a run or step is given: of ``now``, a caller's clock (`stamp`); of this computer's, to the second, when 0.
    Either has its offset from UTC, and its first 19 characters are the local time as a log says it."""
    return stamp(now) if now else datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def begin(job: Job, *, pid: int = 0, log: str = "", due: float = 0.0, now: float = 0.0) -> Run:
    """Record the next run of ``job`` (a first run, a retry, a resume or a review round alike) for work started elsewhere. ``pid`` 0
    is a run that is no local process; `execute` starts the work itself."""
    with _held(job):
        number = _claim(job)
        return write_run(Run(job=job.id, number=number, started=_at(now), pid=int(pid), log=str(log),
                             process_started=(procscan.started_at(int(pid)) or 0.0) if pid else 0.0, due=due, home=job.home))


def never_ran(job: Job, outcome: str, reason: str, *, due: float = 0.0, now: float = 0.0) -> Run:
    """Record the next run of ``job`` as ended ``outcome`` without having started (its time passed, or it was stopped before it), in
    one write. It has no start time; ``due`` is when it was to start."""
    if outcome not in OUTCOMES:
        raise ValueError(f"{outcome!r} is not an outcome of a run: it is done, failed or stopped")
    with _held(job):
        number, ended = _claim(job), _at(now)
        return write_run(Run(job=job.id, number=number, started="", ended=ended, outcome=outcome, reason=reason, due=due, home=job.home))


def finish(run: Run, outcome: str, reason: str = "", *, now: float = 0.0) -> Run:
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
        ended = _at(now)
        steps = tuple(step if step.outcome else replace(step, ended=ended, outcome=outcome, reason=reason) for step in current.steps)
        return write_run(replace(current, ended=ended, outcome=outcome, reason=reason, steps=steps))


def _open(run: Run) -> tuple[Job, Run]:
    """The job of ``run`` and the run as its file has it now, which must still be running."""
    job = load(run.job, home=run.home)
    current = _run_from(_run_path(run, run.number), job)
    if current is None or current.outcome:
        raise ValueError(f"run {run.number} of job {run.job} has ended")
    return job, current


def set_phase(run: Run, phase: str) -> Run:
    """Record what ``run`` does now (``Run.phase``); ValueError once it has ended."""
    job, _ = _open(run)
    with _held(job):
        _, current = _open(run)
        return write_run(replace(current, phase=phase))


def record_process(run: Run, pid: int) -> Run:
    """Record the process doing the step ``run`` is in (0: none), so `stop_run` ends its group and a later look finds it left running."""
    job, _ = _open(run)
    with _held(job):
        _, current = _open(run)
        return write_run(replace(current, pid=pid, process_group=group_of(pid),
                                 process_started=(procscan.started_at(pid) or 0.0) if pid else 0.0))


def begin_step(run: Run, name: str, *, now: float = 0.0) -> Run:
    """Record that ``run`` has begun its step ``name``: a run has one step going at a time, and each is a part of the one run, not a job.
    ValueError when the run has ended or its last step has not."""
    job, _ = _open(run)
    with _held(job):
        _, current = _open(run)
        if current.steps and not current.steps[-1].outcome:
            raise ValueError(f"step {current.steps[-1].name} of run {run.number} has not ended")
        return write_run(replace(current, steps=(*current.steps, Step(name=str(name), started=_at(now)))))


def end_step(run: Run, outcome: str, reason: str = "", *, now: float = 0.0) -> Run:
    """End the step ``run`` is in with ``outcome`` (`OUTCOMES`) and what is said of it (``reason``); the run goes on."""
    if outcome not in OUTCOMES:
        raise ValueError(f"{outcome!r} is not an outcome of a step: it is done, failed or stopped")
    job, _ = _open(run)
    with _held(job):
        _, current = _open(run)
        if not current.steps or current.steps[-1].outcome:
            raise ValueError(f"run {run.number} of job {run.job} is in no step")
        last = replace(current.steps[-1], ended=_at(now), outcome=outcome, reason=reason)
        return write_run(replace(current, steps=(*current.steps[:-1], last)))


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
    none, or has exited. It is asked and not collected: the parent of a process that has just exited still reads how it ended."""
    if not pid or not procscan.alive(pid):
        return 0
    if is_windows():
        return pid
    try:
        return pid if os.getpgid(pid) == pid else 0
    except OSError:
        return 0


def _gone(target: Any) -> bool:
    return target.poll() is not None if hasattr(target, "poll") else not procscan.alive(int(target), reap=True)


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
    if leads and not is_windows():   # the group is the unit: what is left in it is killed at once
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)
    else:   # the processes listed beforehand on Windows; a pid from a record is never taken for a group it did not lead
        procscan.end(tree or ([] if _gone(target) else [pid]), 0.0)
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


BUNDLE_RUNS = "poolhouse.node_launch"
"""The module a bundle with no prepared runtime runs itself (`fleet.frozen_dispatch`): its own node's supervisor, which computes nothing."""


def module_command(module: str, argv: Sequence[str], *, same_interpreter: bool = False, chosen: Any = None) -> list[str]:
    """The words of ``python -m module argv``: this process's own interpreter with ``same_interpreter`` (a source checkout's code
    on its path, any other isolated), else the selected runtime's."""
    if same_interpreter and getattr(sys, 'frozen', False):
        raise ValueError('This detached task needs a Python compute interpreter')
    if chosen is None and getattr(sys, 'frozen', False) and module == BUNDLE_RUNS and runtime.available() is None:
        return [sys.executable, "-m", module, *[str(a) for a in argv]]
    if same_interpreter:
        python, options = sys.executable, ['-B', '-u', *([] if source_checkout() else ['-I'])]
    else:
        chosen = chosen if chosen is not None else runtime.available()
        python, options = (chosen.python, ['-I']) if chosen is not None else (runtime.python(), [])
    return [str(python), *options, "-m", module, *[str(a) for a in argv]]


def detach(module: str, argv: Sequence[str], *, log: Path, lines: Sequence[str] = (),
           same_interpreter: bool = False, disclaimed: bool = False) -> Detached:
    """Run ``python -m module argv`` owned by no terminal, its output appended to ``log``,
    whose header is its ``argv:`` and ``started:`` lines and then ``lines``.

    The caller keeps whatever record it keeps (a job's run, `run_detached`). ``disclaimed`` makes a
    process macOS holds responsible for itself, not for the terminal or app that ran this.
    """
    started = time.strftime("%FT%T")
    rest = [str(a) for a in argv]
    source = source_checkout() if same_interpreter else None
    chosen = None if same_interpreter else runtime.available()
    command = module_command(module, rest, same_interpreter=same_interpreter, chosen=chosen)
    environment = {**os.environ, "PYTHONUNBUFFERED": "1"}
    itself = getattr(sys, 'frozen', False) and command[0] == sys.executable  # a bundle running its own executable (`BUNDLE_RUNS`)
    if chosen is not None or same_interpreter or itself:
        environment = runtime.environment(environment)
    if itself:
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # the child unpacks its own copy: this process's goes when it exits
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
        started = _at()
        child = launch(job.argv, log=log, env=_environment(env), cwd=cwd,
                       header=[f"argv: {' '.join(job.argv)}", f"started: {started[:19]}", *lines])
        run = Run(job=job.id, number=number, started=started, pid=child.pid, process_group=group_of(child.pid), log=str(log),
                  process_started=procscan.started_at(child.pid) or 0.0, home=job.home)
        return write_run(run), child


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
    waiting for the run (`conclude`) finds it ended and leaves it so. A run `stopped` before whose process still lives (that stop was cut off
    in its wait) has its group ended too; any other run that has ended is returned as it is."""
    try:
        stopped = finish(run, "stopped", reason)
    except ValueError:
        stopped = _current(run)
        if stopped.outcome != "stopped":
            return stopped
    if procscan.alive(stopped.pid, stopped.process_started):
        stop_group(stopped.pid, grace_s=grace_s)
    return stopped


def _sequence(job: Job, *, env: dict[str, str] | None, cwd: str | None, log: str | Path | None, lines: Sequence[str]) -> Run:
    """The next run of a job of kind `sequence`: its ``steps`` one after another, each an argv in a process group of its own and a `Step`
    of the run, the first that does not end `done` ending the run `failed` with it as the reason. The run records the pid of the step
    in flight, so `stop_run` ends that group and the steps after it do not start."""
    with _held(job):
        number = _claim(job)
        log = Path(log) if log else _folder(job.id, job.home) / "runs" / f"{number}.log"
        run = write_run(Run(job=job.id, number=number, started=_at(), log=str(log), home=job.home))
    for position, argv in enumerate(job.steps, 1):
        shown = " ".join(argv)
        with _held(job):
            run = _current(run)
            if run.outcome:
                return run
            child = launch(argv, log=log, env=_environment(env), cwd=cwd, header=[f"step {position}: argv: {shown}", f"started: {_now()}", *lines])
            run = write_run(replace(run, pid=child.pid, process_group=group_of(child.pid), process_started=procscan.started_at(child.pid) or 0.0,
                                     steps=(*run.steps, Step(name=shown, started=_at()))))
        code = child.wait()
        run = _current(run)
        if run.outcome:
            return run
        run = end_step(run, "done" if code == 0 else "failed", "" if code == 0 else exit_said(code))
        if code:
            return _ended(run, "failed", f"step {position} ({shown}) failed: {exit_said(code)}")
    return _ended(run, "done")


def _ended(run: Run, outcome: str, reason: str = "") -> Run:
    """`finish` for a driver that may have been stopped meanwhile: the run `stop_run` ended stays as it ended."""
    try:
        return finish(run, outcome, reason)
    except ValueError:
        return _current(run)


def play(job: Job, *, env: dict[str, str] | None = None, cwd: str | None = None, log: str | Path | None = None,
         lines: Sequence[str] = ()) -> Run:
    """Run the next run of ``job`` to its end in this process and return it, ended: a job of kind `sequence` runs its ``steps``, a job of
    kind `check` is its check alone (the run is `done` when it holds), any other runs its ``argv`` and waits for it (`execute`,
    `conclude`). A job without what its kind runs is ValueError."""
    if job.kind == "sequence":
        if not job.steps:
            raise ValueError(f"job {job.id} is of kind sequence and has no steps to run")
        return _sequence(job, env=env, cwd=cwd, log=log, lines=lines)
    if job.kind == "check":
        if job.check is None:
            raise ValueError(f"job {job.id} is of kind check and has no check to hold")
        return _ended(begin(job), "done")
    run, child = execute(job, env=env, cwd=cwd, log=log, lines=lines)
    return conclude(run, child)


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
        gone = watcher.process.poll() is not None if watcher.process is not None else not procscan.alive(watcher.pid, reap=True)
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
    """The watcher `run_detached` starts, ``ID --cwd C [--log L] [--line X]...``: play the job (`play`) and record how the run ended."""
    words = list(argv)
    given: dict[str, Any] = {"--cwd": None, "--log": None, "--line": []}
    for flag, value in zip(words[1::2], words[2::2], strict=True):
        if flag not in given:
            raise SystemExit(f"python -m poolhouse.jobs: {flag} is not a flag")
        if flag == "--line":
            given[flag].append(value)
        else:
            given[flag] = value
    return 0 if play(load(words[0]), cwd=given["--cwd"], log=given["--log"], lines=given["--line"]).outcome == "done" else 1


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
            and procscan.alive(run.pid, run.process_started, reap=True)]


def newest(kind: str, *, home: Path | None = None) -> tuple[Job, Run] | None:
    """The job of ``kind`` whose latest run began last, with that run; None when no job of the kind has run."""
    ran = [(job, run) for job in of_kind(kind, home=home) if (run := latest(job)) is not None]
    return max(ran, key=lambda found: (epoch(found[1].started or found[1].ended), found[1].number), default=None)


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
        for step in run.steps if run else ():
            say(f"  step {step.name}: {step.outcome or 'running'}")
        if run and run.log:
            say(f"  log: {run.log}")
    return 0


if __name__ == "__main__":  # pragma: no cover - the entry point is the watcher `run_detached` starts
    raise SystemExit(watch(sys.argv[1:]))
