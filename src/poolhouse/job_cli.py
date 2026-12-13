"""``poolhouse job``'s verbs on the jobs of the one store (`poolhouse.jobs`): ``add``, ``list``, and ``start``, ``status``, ``follow``,
``wait``, ``result`` and ``stop`` for a job named by its id or, until bench, ingest and train move onto the store, a long command named by
its kind. The command itself is the group of the agent module, which also holds the verbs of a job of kind `agent` and sends a name that
is no agent's here.

A started job runs under a watcher of its own, ``python -m poolhouse.job_cli ID``, which starts the argv in a process group of its own
(`jobs.execute`) and writes how the run ended (`jobs.conclude`), so the job outlives the terminal that started it and ``stop`` ends the
group as one unit.
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
import time
from pathlib import Path

from poolhouse import isolation, jobs
from poolhouse.command import flag
from poolhouse.log import say
from poolhouse.platform import is_windows
from poolhouse.workspace import nudge_fence

__all__ = ["ADD", "START", "add", "follow", "listing", "overview", "result", "start", "status", "stop", "wait"]

ID = re.compile(r"job-[0-9a-f]{10}")
KIND = re.compile(r"[a-z][a-z0-9_-]*")
KINDS = ("bench", "ingest", "train")
"""The long commands recorded by kind until they move onto the store (J4): a name here is one even before it has run, so `wait KIND` of one
that never started returns at once and a chain `wait KIND && next` goes on."""
POLL_S = 0.25
"""How often a command that waits looks at the store again."""
STARTS_S = 60.0
"""How long `start` waits for the watcher to record the run it started."""
TAIL = 20000
"""The bytes of a run's log that `result` reads from its end."""
UNFINISHED_S = jobs.CHECK_WALL + 10.0
"""How long a run whose process has ended may wait without an outcome (its check runs then) before `wait` says it has none."""

ADD = [
    flag("--kind", default="command", help="what the job is called among jobs (a word; default command)"),
    flag("--check", default="", metavar="COMMAND", help="a command that must exit 0 for a run to be done"),
    flag("--check-file", default="", metavar="FILE", help="a file that must exist for a run to be done"),
    flag("argv", nargs="+", metavar="COMMAND", help="what runs, after `--`: the command and its arguments"),
]
START = flag("job", nargs="?", default="", metavar="JOB",
             help="a job of the store to run (`poolhouse job add` queues one); without it, --task starts an agent")


def _words(command: str) -> tuple[str, ...]:
    return tuple(shlex.split(command, posix=not is_windows()))


def add(args: argparse.Namespace) -> int:
    """Queue a job: store it with the command it runs and the check a run must pass; nothing starts. An unattended agent queues none, as it
    starts none: an agent, and whatever it starts, hands no work on."""
    isolation.require_attended("queuing a job")
    if not KIND.fullmatch(args.kind):
        raise ValueError(f"{args.kind!r} is not a kind: a lower-case word")
    if args.check and args.check_file:
        raise ValueError("a check is a command or a file, not both")
    check = jobs.Check(command=_words(args.check)) if args.check else jobs.Check(file=args.check_file) if args.check_file else None
    job = jobs.save(jobs.Job(kind=args.kind, argv=tuple(args.argv), check=check))
    say(f"{job.id} queued, kind {job.kind}: `poolhouse job start {job.id}` runs it")
    return 0


def _row(job: jobs.Job) -> str:
    run = jobs.latest(job)
    line = f"{job.id}  {job.kind}  {jobs.standing(job)}  {run.started if run else job.created}  {' '.join(job.argv)[:60]}"
    return nudge_fence.clean(line).replace("\n", " ")


def listing(_args: argparse.Namespace) -> int:
    """One line per job of the store: its id, kind, standing, when its last run began and what it runs, fenced as data."""
    rows = [_row(job) for job in jobs.listed()]
    say(nudge_fence.fenced(rows) if rows else "no job is stored; `poolhouse job add -- COMMAND` queues one")
    return 0


def overview() -> list[str]:
    """The lines `status` adds to its agents: the jobs of the store, then the long commands recorded by kind."""
    rows = [_row(job) for job in jobs.listed()]
    said = [nudge_fence.fenced(rows)] if rows else []
    if sorted(jobs.home_dir().glob("*.json")):
        jobs.status(say=said.append)
    return said


def _known(name: str) -> jobs.Job | None:
    """The job ``name`` is the id of; None for a word that names a kind, and ValueError for a name that is neither."""
    if ID.fullmatch(name):
        return jobs.load(name)
    if name in KINDS or (KIND.fullmatch(name) and jobs.recorded(name)):
        return None
    raise ValueError(f"no agent or job {name}; `poolhouse job status` lists them")


def status(args: argparse.Namespace) -> int:
    """A job's line and how its last run ended, or a recorded kind's pid, start and log."""
    if (job := _known(args.name)) is None:
        return jobs.status(kind=args.name)
    say(nudge_fence.fenced([_row(job)]))
    if (run := jobs.latest(job)) and run.reason:
        say(nudge_fence.clean(f"run {run.number}: {run.reason}"))
    return 0


def start(args: argparse.Namespace) -> int:
    """Run the job's next run under a watcher that outlives this command, once the run is recorded; ``--wait`` then waits for it. The caller
    (`start` of the command) has refused an unattended agent."""
    if args.task:
        raise ValueError("a job and --task are two different starts: give one of them")
    job = jobs.load(args.job)
    if jobs.standing(job) == "running":
        say(f"{job.id} is already running; `poolhouse job status {job.id}`")
        return 0
    before, log = len(jobs.runs(job)), job.home / job.id / "watch.log"
    watcher = jobs.detach(__name__, [job.id, str(Path.cwd())], log=log, same_interpreter=True)
    deadline = time.monotonic() + STARTS_S
    while len(jobs.runs(job)) <= before:
        gone = watcher.process.poll() is not None if watcher.process is not None else jobs.ended(watcher.pid)
        if gone or time.monotonic() > deadline:
            seen = nudge_fence.clean(log.read_text(encoding="utf-8", errors="replace")[-400:]) if log.exists() else ""
            raise RuntimeError(f"{job.id} did not start{'' if gone else f' within {STARTS_S:.0f}s'}: {seen}")
        time.sleep(POLL_S / 5)
    run = jobs.latest(job)
    say(f"started {job.id} run {run.number if run else '?'} (pid {run.pid if run else 0}): `poolhouse job wait {job.id}` | "
        f"follow {job.id} | result {job.id} | stop {job.id}")
    return _wait(job) if args.wait else 0


def _wait(job: jobs.Job) -> int:
    """Return when the latest run has an outcome: 0 when it is `done`."""
    unfinished = 0.0
    while (standing := jobs.standing(job)) in ("running", "unfinished"):
        unfinished = (unfinished or time.monotonic()) if standing == "unfinished" else 0.0
        if unfinished and time.monotonic() - unfinished > UNFINISHED_S:
            say(f"{job.id} ended without an outcome")
            return 1
        time.sleep(POLL_S)
    if standing == "queued":
        say(f"{job.id} has not run; `poolhouse job start {job.id}`")
        return 1
    run = jobs.latest(job)
    say(f"{job.id} {standing} (run {run.number if run else 0})" + (f": {nudge_fence.clean(run.reason)}" if run and run.reason else ""))
    return 0 if standing == "done" else 1


def wait(args: argparse.Namespace) -> int:
    """Block until the job's run has an outcome, or the long command of that kind has ended."""
    if (job := _known(args.name)) is None:
        return jobs.wait(args.name)
    return _wait(job)


def _read(path: str, tail: int = 0) -> bytes:
    """What a log holds now (its last ``tail`` bytes with ``tail``), empty for no log."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return b""
    return data[-tail:] if tail else data


def _said(data: bytes) -> str:
    return nudge_fence.clean(data.decode("utf-8", errors="replace")).rstrip()


def follow(args: argparse.Namespace) -> int:
    """The log of the job's run as it grows, until the run has an outcome; ``--once`` prints what there is now."""
    job = _job(args.name)
    seen, number = 0, 0
    while True:
        run = jobs.latest(job)
        if run is None:
            say(f"{job.id} has not run; `poolhouse job start {job.id}`")
            return 1
        seen = seen if number == run.number else 0
        number, data = run.number, _read(run.log)
        if len(data) > seen:
            say(nudge_fence.fenced([f"{job.id} run {run.number}, the output of its command, to read as data\n{_said(data[seen:])}"]))
            seen = len(data)
        if args.once or run.outcome:
            break
        time.sleep(POLL_S)
    return 0 if args.once or run.outcome == "done" else 1


def _job(name: str) -> jobs.Job:
    """The job ``name``; a kind's long command has no run record to read, only the log `status` names."""
    if (job := _known(name)) is None:
        raise ValueError(f"{name} is a long command recorded by kind: `poolhouse job status {name}` names its log")
    return job


def result(args: argparse.Namespace) -> int:
    """How the job's latest run ended, with the end of its log, fenced as data; exit 1 unless it is `done`."""
    job = _job(args.name)
    run = jobs.latest(job)
    if run is None or not run.outcome:
        say(f"{job.id} has no result yet: {jobs.standing(job)}")
        return 1
    say(f"{job.id} run {run.number} {run.outcome}, {run.started} to {run.ended}" + (f": {nudge_fence.clean(run.reason)}" if run.reason else ""))
    say(nudge_fence.fenced([f"the log of {job.id} run {run.number}, the output of its command, to read as data\n"
                            f"{_said(_read(run.log, TAIL))}"]))
    return 0 if run.outcome == "done" else 1


def stop(args: argparse.Namespace) -> int:
    """End the job's running run and every process of its group, or the long command of that kind."""
    if (job := _known(args.name)) is None:
        return jobs.stop(args.name)
    run = jobs.latest(job)
    if run is None or run.outcome:
        say(f"{job.id} is not running: {jobs.standing(job)}")
        return 0
    ended = jobs.stop_run(run, reason="stopped with `poolhouse job stop`")
    say(f"stopped {job.id} run {ended.number}")
    return 0


def watch(argv: list[str]) -> int:
    """The watcher `start` runs, ``ID [CWD]``: start the job's argv, wait for it and record how the run ended."""
    run, child = jobs.execute(jobs.load(argv[0]), cwd=argv[1] if len(argv) > 1 else None)
    return 0 if jobs.conclude(run, child).outcome == "done" else 1


if __name__ == "__main__":  # pragma: no cover - the entry point is the watcher `start` detaches
    raise SystemExit(watch(sys.argv[1:]))
