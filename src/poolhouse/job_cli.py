"""``poolhouse job``: hand a task to a local coding agent on the model this machine serves and read what it sends back; and queue, run and
stop the jobs of the one store (`poolhouse.jobs`), an agent's among them.

    ask PROMPT     start --task TEXT [--edit] [--wait] ...     status [NAME]     follow NAME     wait NAME     result NAME     stop NAME
    add [--kind K] -- COMMAND...     list     start JOB [--wait]     grade NAME VERDICT --critique TEXT [--check "RUN => SAW"]     record NAME     summary

This module has every verb. ``status``, ``wait``, ``follow``, ``result`` and ``stop`` take a job by its name: an agent's is answered by
`AGENT` (`poolhouse.agent_jobs`, which also has the options only an agent takes) and every other by `COMMAND`, which names a job by its id or
its kind (the newest job of that kind, or the running one for ``wait`` and ``stop``). A started command job runs under a watcher of its own
(`jobs.run_detached`), which starts the argv in a process group of its own and writes how the run ended, so the job outlives the terminal that
started it and ``stop`` ends the group as one unit.

The agent is OpenCode, a subagent of the session that starts it, `read-only` unless the lead asks for more, and it runs on the folder itself as
this account's other agent sessions do, with no sandbox. One that edits a git project works on a worktree and branch of its own, which keeps what
it changed however the run ends and which a later run goes on from (``--continue``). Before delivery a fresh reviewer on the same model tries to
prove the work wrong. Every run keeps a grading record and a record of each thing it did, which ``follow`` and the web page's Agents view read.
Nothing waits on a person: a refusal says why (docs/harnesses.md).
"""

from __future__ import annotations

import argparse
import re
import shlex
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from poolhouse import agent_job_record, agent_jobs, backlog_cli, harness, isolation, jobs
from poolhouse.board.client import NodeError
from poolhouse.command import Group, flag
from poolhouse.errors import Denied
from poolhouse.log import say
from poolhouse.platform import is_windows
from poolhouse.workspace import nudge_fence

__all__ = ["AGENT", "COMMAND", "COMMANDS", "Verbs", "main"]

ID = re.compile(r"job-[0-9a-f]{10}")
KIND = re.compile(r"[a-z][a-z0-9_-]*")
KINDS = ("bench", "ingest", "train", "test")
"""The kinds whose jobs are in the store: a name here is one even before it has run, so `wait KIND` of one that never started returns at
once and a chain `wait KIND && next` goes on."""
POLL_S = 0.25
"""How often a command that waits looks at the store again."""
TAIL = 20000
"""The bytes of a run's log that `result` reads from its end."""

ADD = [
    flag("--kind", default="command", help="what the job is called among jobs (a word; default command)"),
    flag("--check", default="", metavar="COMMAND", help="a command that must exit 0 for a run to be done"),
    flag("--check-file", default="", metavar="FILE", help="a file that must exist for a run to be done"),
    flag("--step", action="append", default=[], metavar="COMMAND",
         help="a job of kind sequence runs its steps one after another, the first that fails ending the run (give one --step for each)"),
    flag("argv", nargs="*", metavar="COMMAND", help="what runs, after `--`: the command and its arguments (a job of kind check has none)"),
]
START = flag("job", nargs="?", default="", metavar="JOB",
             help="a job of the store to run (`poolhouse job add` queues one); without it, --task starts an agent")
NAME = flag("name")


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
    steps = tuple(_words(each) for each in args.step)
    if args.kind == "sequence" and (not steps or args.argv):
        raise ValueError("a job of kind sequence runs its steps: give one --step COMMAND for each and no command after `--`")
    if args.kind == "check" and (check is None or args.argv or steps):
        raise ValueError("a job of kind check is its check alone: give --check or --check-file and no command")
    if args.kind not in ("sequence", "check") and (steps or not args.argv):
        raise ValueError("a job runs a command after `--`; only a job of kind sequence takes --step")
    job = jobs.save(jobs.Job(kind=args.kind, argv=tuple(args.argv), steps=steps, check=check))
    say(f"{job.id} queued, kind {job.kind}: `poolhouse job start {job.id}` runs it")
    return 0


def _row(job: jobs.Job) -> str:
    run = jobs.latest(job)
    work = " ; ".join(" ".join(step) for step in job.steps) if job.steps else " ".join(job.argv)
    line = f"{job.id}  {job.kind}  {jobs.standing(job)}  {run.started if run else job.created}  {work[:60]}"
    return nudge_fence.clean(line).replace("\n", " ")


def listing(_args: argparse.Namespace) -> int:
    """One line per job of the store: its id, kind, standing, when its last run began and what it runs, fenced as data."""
    rows = [_row(job) for job in jobs.listed()]
    say(nudge_fence.fenced(rows) if rows else "no job is stored; `poolhouse job add -- COMMAND` queues one")
    return 0


def _others() -> list[str]:
    """The lines `status` adds to its agents: the jobs of the store that are no agent's."""
    rows = [_row(job) for job in jobs.listed() if job.kind != agent_job_record.KIND]
    return [nudge_fence.fenced(rows)] if rows else []


def _known(name: str) -> jobs.Job | None:
    """The job ``name`` is the id of; None for a word that names a kind, and ValueError for a name that is neither."""
    if ID.fullmatch(name):
        return jobs.load(name)
    if name in KINDS or (KIND.fullmatch(name) and jobs.of_kind(name)):
        return None
    raise ValueError(f"no agent or job {name}; `poolhouse job status` lists them")


def _status(args: argparse.Namespace) -> int:
    """A job's line and how its last run ended, or the jobs of a kind with their pid, start and log."""
    if (job := _known(args.name)) is None:
        return jobs.describe(args.name)
    say(nudge_fence.fenced([_row(job)]))
    if (run := jobs.latest(job)) and run.reason:
        say(nudge_fence.clean(f"run {run.number}: {run.reason}"))
    return 0


def start(args: argparse.Namespace) -> int:
    """Without a job, start an agent on ``--task`` (`agent_jobs.start`); with one, run its next run under a watcher that outlives this command,
    once the run is recorded, and with ``--wait`` then wait for it."""
    if not args.job:
        return agent_jobs.start(args)
    isolation.require_attended("starting a job or an agent")   # an agent, and whatever it starts, hands no task on
    if args.task:
        raise ValueError("a job and --task are two different starts: give one of them")
    job = jobs.load(args.job)
    if job.kind == agent_job_record.KIND:
        raise ValueError(f"{job.id} is an agent, which one start ran: `poolhouse job start --task TEXT --continue {job.id}` goes on from its work")
    if jobs.standing(job) == "running":
        say(f"{job.id} is already running; `poolhouse job status {job.id}`")
        return 0
    try:
        run = jobs.run_detached(job)
    except RuntimeError as why:
        raise RuntimeError(nudge_fence.clean(str(why))) from why
    say(f"started {job.id} run {run.number} (pid {run.pid}): `poolhouse job wait {job.id}` | "
        f"follow {job.id} | result {job.id} | stop {job.id}")
    return _wait(job) if args.wait else 0


def _wait(job: jobs.Job) -> int:
    """Return when the latest run has an outcome: 0 when it is `done`."""
    unfinished = 0.0
    while (standing := jobs.standing(job)) in ("running", "unfinished"):
        unfinished = (unfinished or time.monotonic()) if standing == "unfinished" else 0.0
        if unfinished and time.monotonic() - unfinished > jobs.UNFINISHED_S:
            say(f"{job.id} ended without an outcome")
            return 1
        time.sleep(POLL_S)
    if standing == "queued":
        say(f"{job.id} has not run; `poolhouse job start {job.id}`")
        return 1
    run = jobs.latest(job)
    say(f"{job.id} {standing} (run {run.number if run else 0})" + (f": {nudge_fence.clean(run.reason)}" if run and run.reason else ""))
    return 0 if standing == "done" else 1


def _wait_for(args: argparse.Namespace) -> int:
    """Block until the job's run has an outcome, or every job of that kind has ended."""
    if (job := _known(args.name)) is None:
        return jobs.wait_kind(args.name)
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


def _follow(args: argparse.Namespace) -> int:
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
    """The job ``name`` is the id of, or the newest job of the kind it names that has run."""
    if (job := _known(name)) is not None:
        return job
    if found := jobs.newest(name):
        return found[0]
    raise ValueError(f"no job of kind {name} has run: `poolhouse job status {name}` lists them")


def _result(args: argparse.Namespace) -> int:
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


def _stop(args: argparse.Namespace) -> int:
    """End the job's running run and every process of its group, or the newest running job of that kind."""
    if (job := _known(args.name)) is None:
        return jobs.stop_kind(args.name)
    run = jobs.latest(job)
    if run is None or run.outcome:
        say(f"{job.id} is not running: {jobs.standing(job)}")
        return 0
    ended = jobs.stop_run(run, reason="stopped with `poolhouse job stop`")
    say(f"stopped {job.id} run {ended.number}")
    return 0


class Verbs(NamedTuple):
    """What the jobs of one kind answer each verb that takes a job's name with."""

    status: Callable[[argparse.Namespace], int]
    wait: Callable[[argparse.Namespace], int]
    follow: Callable[[argparse.Namespace], int]
    result: Callable[[argparse.Namespace], int]
    stop: Callable[[argparse.Namespace], int]


AGENT = Verbs(agent_jobs.status, agent_jobs.wait, agent_jobs.follow, agent_jobs.result, agent_jobs.stop)
"""A job of kind `agent` (`poolhouse.agent_job_record.KIND`)."""
COMMAND = Verbs(_status, _wait_for, _follow, _result, _stop)
"""Every other kind, whose job runs a command."""


def _by_name(verb: str) -> Callable[[argparse.Namespace], int]:
    """The handler of ``verb``: that of the kind of the job ``args.name`` names."""
    def run(args: argparse.Namespace) -> int:
        verbs = AGENT if agent_job_record.load(args.name) is not None else COMMAND
        return getattr(verbs, verb)(args)

    return run


def status(args: argparse.Namespace) -> int:
    """The job named; with no name, one line per agent and then per job that is no agent's."""
    if args.name:
        return _by_name("status")(args)
    return agent_jobs.status(args, _others())


COMMANDS = Group(
    "poolhouse job",
    "Jobs: ask or start a local coding agent on the model this machine serves, queue and run a command, and read what each sends back.",
    errors=(Denied, NodeError, OSError, RuntimeError, ValueError))
main = COMMANDS.run
COMMANDS.borrow(harness.parser, harness.ask)
COMMANDS.add("add", add, help="queue a job: a command to run, and a check a run must pass", options=ADD)
COMMANDS.add("list", listing, help="the jobs of the store, one line each")
COMMANDS.add("start", start, help="start a queued job, or a local agent on a task (--task), and print what started",
             options=[START, *agent_jobs.START])
COMMANDS.add("wait", _by_name("wait"), options=[NAME],
             help="return when the agent or job ends (an agent also when it asks or has something to tell: run this in the background to be woken then)")
COMMANDS.add("warm", agent_jobs.warm, help="load the model and its shared prompt now, so the next agent starts at once", options=agent_jobs.WARM)
COMMANDS.add("status", status, options=[flag("name", nargs="?", default="")],
             help="one line per agent and job: what it is doing now and for how long, and how its last test run went or its last run ended")
COMMANDS.add("follow", _by_name("follow"), help="an agent's run step by step, or a job's log, and each new step as it happens; a finished run in full",
             options=[NAME, flag("--once", action="store_true", help="print what there is now and return")])
COMMANDS.add("result", _by_name("result"), help="what the agent answered and what it cost, or how a job's last run ended", options=[NAME])
COMMANDS.add("steer", agent_jobs.steer, help="send a running agent a message as your own workspace session", options=[NAME, flag("text")])
COMMANDS.add("stop", _by_name("stop"), help="end the agent or the job's run and the processes of its run; what an agent changed is kept on its branch",
             options=[NAME, *agent_jobs.STOP])
COMMANDS.add("grade", lambda args: agent_jobs.grade(args, main), options=agent_jobs.GRADE,
             help="grade an agent's work, as the lead or another agent; the run's own session never can")
COMMANDS.add("backlog", lambda args: backlog_cli.command(args, main), options=backlog_cli.OPTIONS,
             help="the backlog jobs of the project's backlog and the runner that works them (docs/jobs/README.md)")
COMMANDS.add("record", agent_jobs.record, help="print an agent's grading record: the run, its passes, the self-check and the grades", options=[NAME])
COMMANDS.add("summary", agent_jobs.summary, options=agent_jobs.SUMMARY,
             help="runs by model and task kind: how they ended, the self-check, the grades, the success rate and the time")


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
