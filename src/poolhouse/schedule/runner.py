"""One job's own process (``poolhouse schedule hold ID``, started by `spawn`). It waits for the job's time, takes the device
when it is free, runs the steps one at a time as the steps of one run of the job (`poolhouse.jobs`), records what came of each and
tells whoever scheduled it.

One process holds a job at a time (`record.RUNNER_LOCK`). It belongs to no terminal, app or daemon, so quitting or updating
any of them leaves it running; one that only waits moves to a newly selected runtime that has jobs with a schedule by starting its
successor, and keeps the job when the successor does not take it. A time that passes without a start is a run that never started,
with why, never dropped. A job whose process ended while it ran is failed, and nothing of it is run a second time. Of a job that
repeats, only the run ends so (`Runner._ran`).

A disk that refuses a write ends nothing: the write is held and made with the next, and nothing starts unrecorded.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from poolhouse import agent_job_record, caller, jobs, procscan, runtime, schedule_record as record
from poolhouse.lock import Busy, only_one
from poolhouse.log import say, warn
from poolhouse.schedule import checks, execute, notice, spawn, steps, who
from poolhouse.schedule.device import TURN_S, Device, served
from poolhouse.schedule.power import SOON_S, Awake
from poolhouse.serve.process import kill_process_tree

__all__ = ["GAP_S", "HANDOVER_BEFORE_S", "LOG_MOST", "POLL_S", "SETTLE_S", "STEP_WAIT_S", "Runner", "World", "following", "hold"]

POLL_S = 15.0
GAP_S = 180.0
"""A waiting job unchecked for this long past `POLL_S` was not being watched: the computer slept, or its process was gone."""
STEP_WAIT_S = 6 * 3600.0
"""How long a started job waits for the device again before a bench step, should its reservation have been lost."""
HANDOVER_BEFORE_S = 300.0
"""A job due sooner than this keeps its process: none is started anew just before the time."""
SETTLE_S = 7 * 86400.0
"""How long the process of an ended run stays to write what the disk refused."""
LOG_MOST = 8 * 1024 * 1024
"""Past this size the log of a job that repeats keeps only its newer half."""
STEPS = {"bench": execute.bench, "agent-job": execute.agent_job, "check": checks.step, "remove-model": execute.remove}


@dataclass(frozen=True)
class World:
    """What a job's process reads and does around it: the time, waiting, telling, which runtime is selected and whether it has
    jobs with a schedule, and how often a step in flight is looked at."""

    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep
    tell: Callable[[record.Record, jobs.Run | None, float], str] = notice.send
    selection: Callable[[], Any] = runtime.selection_prefix
    look_s: float = execute.LOOK_S
    runs: Callable[[Any], bool] = spawn.runs_jobs


def following(at: float, every: float, window: float, now: float) -> float:
    """When a job due at ``at`` and each ``every`` seconds after is due next, once its run for ``at`` is over at ``now``: the
    newest of those times that has come since and may still start, else the one after. Times passed by are not made up."""
    due = at + max(0.0, (now - at) // every) * every
    return due if due > at and now <= due + window else due + every


class Runner:
    """The job ``job`` as its process drives it."""

    def __init__(self, job: str, world: World | None = None, *, device: Device | None = None, awake: Awake | None = None) -> None:
        self.job, self.world = job, world or World()
        self.device = device or Device(job, say=self.say)
        self.awake = awake or Awake()
        self._log: Any = None
        self._owed: list[Callable[[], object]] = []
        self._born: Any = None
        self._run: jobs.Run | None = None
        """The run in hand, as it was begun or found."""
        self._steps: list[jobs.Step] = []
        """Its steps as this process has recorded them, or is to."""

    def say(self, line: str) -> None:
        if self._log is not None:
            with contextlib.suppress(OSError):  # a full disk: the line is lost and the job goes on
                self._log.write(f"{time.strftime('%H:%M:%S')} {line}\n".encode())

    def read(self) -> record.Record:
        return record.need(self.job)

    def keep(self, write: Callable[[], object] | None = None) -> bool:
        """Make ``write``, after any the disk refused earlier. One it refuses now is held here and made with the next; whether all are
        made."""
        if write is not None:
            self._owed.append(write)
        while self._owed:
            try:
                self._owed[0]()
            except OSError as why:
                self.say(f"the job's record could not be written, and is tried again: {why}")
                return False
            self._owed.pop(0)
        return True

    def _set(self, **kept: Any) -> bool:
        """Keep ``kept`` beside the job (``schedule.json``)."""
        return self.keep(lambda: record.update(self.job, lambda side: side.update(kept)))

    def _audit(self, event: str, **said: Any) -> None:
        try:
            caller.record(event, job=self.job, **said)
        except OSError as why:
            self.say(f"the audit log could not be written ({event}): {why}")

    def run(self) -> str:
        """Drive the job as far as this process takes it: the outcome it ended with, or ``handover`` when a successor should wait."""
        with (record.folder(self.job) / "log").open("ab", buffering=0) as self._log:
            try:
                self._born = self.world.selection()
                while (outcome := self._once()) == "waiting":  # a job that repeats, on to its next time
                    pass
                return outcome
            finally:
                self.awake.release()

    def _gone(self) -> bool:
        """Whether the job's record is no longer there, which leaves this process nothing to wait for or to run."""
        if found := record.recordless(record.folder(self.job)):
            self.say("its record is gone, so there is nothing left to run: this process ends")
        return found

    def _once(self) -> str:
        """One run of the job, or what is left of one: what `run` returns, or ``waiting`` when the job goes on to another."""
        if self._gone():
            return "gone"
        job = self.read()
        if job.state in jobs.OUTCOMES:
            self._notice(job)
            return job.state
        if job.state == "running":
            return self._interrupted(job)
        if job.every and job.runs and job.runs[-1].due >= job.at:   # its run for this time is over, and the next time was not kept
            self._next(job)
            self._settle()
            return "waiting"
        outcome = self._wait()
        return self._run_steps() if outcome == "running" else outcome

    # -- waiting ---------------------------------------------------------------------------

    def _wait(self) -> str:
        while True:
            if self._gone():
                return "gone"
            job = self.read()
            if job.state in jobs.OUTCOMES:
                self._notice(job)
                return job.state
            if cancel := job.side.get("cancel"):
                return self._end("stopped", f"cancelled by {cancel['by']}")
            now = self.world.clock()
            if now > job.latest:
                return self._end("failed", record.MISSED + self._missed(job, now))
            early = job.at - now
            if early > 0:
                # a job that repeats waits for ever, so it keeps nothing awake, and moves between two runs however close
                self.awake.hold("waiting" if early < SOON_S and not job.every else "")
                margin = min(HANDOVER_BEFORE_S, job.every / 2) if job.every else HANDOVER_BEFORE_S
                if early > margin and (chosen := self.world.selection()) != self._born and self.world.runs(chosen):
                    return "handover"
                self._checked("")
                self.world.sleep(min(POLL_S, early))
                continue
            self.awake.hold("waiting")
            alone = any(steps.alone(step) for step in job.steps)
            if not (why := self.device.take(alone=alone) if steps.waits_for_device(job.steps) else ""):
                outcome, why = self._begin()
                if outcome:
                    return outcome
            if why != job.side.get("why"):
                self.say(f"waiting: {why}")
            self._checked(why)
            self.world.sleep(POLL_S)

    def _checked(self, why: str) -> None:
        self._set(checked=self.world.clock(), why=why)

    @staticmethod
    def _missed(job: record.Record, now: float) -> str:
        checked, last = float(job.side.get("checked") or 0), str(job.side.get("why") or "")
        window = f"it could start from {record.when(job.at)} to {record.when(job.latest)}"
        if checked < job.at:
            return (f"{window}, and nothing checked it in that time: the computer was asleep or off, or no process of the job "
                    f"was running")
        if min(now, job.latest) - checked > GAP_S + POLL_S:
            return (f"{window}; from {record.when(checked)} the computer slept or the job's process was not running, and before "
                    f"that the device was not free: {last}")
        return f"{window}, and the device was not free: {last}"

    def _begin(self) -> tuple[str, str]:
        """Begin the job's next run: ``("running", "")``, what the job came to when it was cancelled meanwhile, or ``("", why)`` when
        it could not be recorded, so nothing may start yet."""
        cancel = None
        try:
            with record.locked():
                job = self.read()
                cancel = job.side.get("cancel")
                if not cancel:
                    self._run = jobs.begin(job.job, due=job.at, now=self.world.clock(), log=str(record.folder(self.job) / "log"))
        except OSError as why:
            self.device.give_back()
            return "", f"the start could not be recorded, so nothing was started: {why}"
        if cancel:
            self.device.give_back()
            return self._end("stopped", f"cancelled by {cancel['by']}"), ""
        self._set(why="")
        self._audit("schedule.run", scheduled_by=job.by.get("who", ""), agent=job.by.get("agent", ""))
        self.say("starting")
        return "running", ""

    # -- running ---------------------------------------------------------------------------

    def _stop(self) -> str:
        try:
            job = self.read()
        except OSError as why:
            self.say(f"the job's record could not be read: {why}")
            return ""
        if cancel := job.side.get("cancel"):
            return f"cancelled by {cancel['by']}"
        hours = job.side.get("max_hours")
        if hours is not None and self.world.clock() - job.started > hours * 3600:
            return f"the job ran past its {hours:g} hours"
        return ""

    def _begin_step(self, step: dict[str, Any]) -> None:
        run, now, name = self._run, self.world.clock(), step["words"]
        self._steps.append(jobs.Step(name, jobs.stamp(now)))
        self.keep(lambda: jobs.begin_step(run, name, now=now))

    def _end_step(self, step: dict[str, Any], state: str, why: str) -> None:
        """End the step in hand as ``state``: ``ok``, ``failed`` or ``skipped``."""
        run, now = self._run, self.world.clock()
        outcome, said = "failed" if state == "failed" else "done", record.SKIPPED + why if state == "skipped" else why
        self._steps[-1] = replace(self._steps[-1], ended=jobs.stamp(now), outcome=outcome, reason=said)
        self.keep(lambda: jobs.end_step(run, outcome, said, now=now))
        self.say(f"step {step['n']} ({step['words']}): {state}" + (f": {why}" if why else ""))

    def _child(self, pid: int) -> None:
        run = self._run
        self.keep(lambda: jobs.record_process(run, pid))

    def _awaiting(self, name: str) -> None:
        self._set(awaiting=name)

    def _step_run(self, job: record.Record) -> execute.Run:
        return execute.Run(job, self._log, self._stop, self._child, self.world.look_s, self._awaiting)

    def _device_again(self) -> str:
        """Hold the device for the next bench step, waiting for it should it have been lost; why it could not be held."""
        began = self.world.clock()
        while why := self.device.take(alone=True):
            if stopped := self._stop():
                return stopped
            if self.world.clock() - began > STEP_WAIT_S:
                return f"the device was not free again within {STEP_WAIT_S / 3600:g} hours: {why}"
            self._set(why=f"waiting between steps: {why}")
            self.world.sleep(POLL_S)
        self._set(why="")
        return ""

    def _device_empty(self) -> str:
        """Reserve the device for a check that needs it empty, stopping nothing; "" once it is reserved. A server that is up is
        why it cannot be, at once, since it stays up. Other work on the device is waited for, `TURN_S` at most."""
        began, said = self.world.clock(), ""
        while why := self.device.take(alone=True, stop=False):
            up = served(wire=self.device.wire)
            if up or self._stop() or self.world.clock() - began >= TURN_S:
                return "; ".join(up) or why
            if why != said:
                self.say(f"waiting its turn: {why}")
                said = why
            self.world.sleep(POLL_S)
        return ""

    def _run_steps(self) -> str:
        job = self.read()
        run = self._step_run(job)
        self.awake.hold("running")
        failed_smoke, bad, step, ran = 0, False, None, False
        # what a later removal rests on: whether a step kept a result, and the first measuring step that kept nothing usable
        proven, lacking, held_back, before = False, "", False, 0
        short: list[str] = []
        try:
            for step in job.steps:
                if self._stop():
                    break
                removal, skip = step["kind"] == "remove-model", ""
                before += not removal
                if step["role"] == "then" and failed_smoke:
                    skip = f"its smoke (step {failed_smoke}) failed"
                elif removal and bad:
                    skip = "a model is removed only when every step before it passed"
                elif removal and (lacking or (before and not proven)):
                    skip = "a model is removed only after usable results: " + (lacking or "no step before it kept a result")
                    held_back = True
                failed_smoke = 0
                self._begin_step(step)
                state, why = ("skipped", skip) if skip else self._one(run, step)
                unusable = False
                if state == "ok" and step["kind"] == "agent-job":
                    proven = True
                elif state == "ok" and step.get("measures"):
                    lack = execute.unusable(run, step)
                    why, unusable = lack or why, bool(lack)
                    proven = proven or not lack
                    lacking = lacking or (f"step {step['n']} {lack}" if lack else "")
                self._end_step(step, state, why)
                if state != "ok" or unusable:
                    short.append(f"step {step['n']} {state}: {why}")
                if state == "failed":   # a check that could not be made says why and fails nothing
                    bad = True
                    failed_smoke = step["n"] if step["role"] == "smoke" else 0
            ran = True
        finally:
            if not ran:
                self._end("failed", "the job's process ended" + (f" during step {step['n']}" if step else "")
                          + " (the computer shut down, the process was told to stop, or it failed: runner.log in the job's folder "
                            "has the cause); nothing of it is run again")
        if cancel := self.read().side.get("cancel"):
            return self._end("stopped", f"cancelled by {cancel['by']}")
        stopped = self._stop()
        return self._end("failed" if bad or held_back or stopped else "done", stopped or "; ".join(short)[:600])

    def _one(self, run: execute.Run, step: dict[str, Any]) -> tuple[str, str]:
        if step.get("kind") == "check" and steps.alone(step):
            if why := self._device_empty():
                return "skipped", f"{step['check']} needs the device empty and did not run: {why}"
        elif steps.alone(step):
            if why := self._device_again():
                return "failed", why
        else:
            self.device.give_back()   # an agent job leases its own model, and a removal needs no device
        if step.get("kind") not in STEPS:   # a record edited or from another Poolhouse: fail the step, never the process
            return "failed", f"this Poolhouse does not run a step of kind {step.get('kind')!r}"
        try:
            return STEPS[step["kind"]](run, step)
        except (OSError, ValueError, RuntimeError) as why:
            return "failed", f"{type(why).__name__}: {why}"

    def _interrupted(self, job: record.Record) -> str:
        """End a job whose earlier process is gone. A step it left running is waited for, never ended, unless cancelled or past the
        job's time: its result is not known either way."""
        run = self._run = job.current
        self._steps = list(run.steps)
        name = str(job.side.get("awaiting") or "")
        while True:
            alive = bool(run.pid and run.process_started and procscan.alive(run.pid, run.process_started, tolerance=1.0))
            if not alive and not (name and agent_job_record.state_of(name)[0] in agent_job_record.LIVE):
                break
            if self._stop():
                if alive:
                    kill_process_tree(run.pid, grace_s=60.0)
                if name:
                    execute.stop_agent_job(self._step_run(job), name)
                break
            self._checked("a step an earlier process of this job started is still running")
            self.world.sleep(POLL_S)
        during = f", during step {len(run.steps)}" if run.steps and not run.steps[-1].outcome else ""
        return self._end("failed", "the job's process ended while it ran" + during
                         + " (the computer restarted, or the process was killed); that step's result is not known, later steps "
                           "did not run and nothing is run again")

    # -- ending ----------------------------------------------------------------------------

    def _end(self, outcome: str, reason: str) -> str:
        """End the run in hand, or record one that never started, as ``outcome``. Of a job that repeats, unless cancelled, only the
        run ends: ``waiting`` is returned."""
        job, now = self.read(), self.world.clock()
        run, self._run = self._run, None
        if run is None:
            self.keep(lambda: jobs.never_ran(job.job, outcome, reason, due=job.at, now=now))
            run = jobs.Run(job=job.id, number=0, started="", due=job.at)
        else:
            began = run
            self.keep(lambda: jobs.finish(began, outcome, reason, now=now))
            run = replace(run, steps=tuple(each if each.outcome else replace(each, outcome=outcome, reason=reason) for each in self._steps))
        ran = replace(run, ended=jobs.stamp(now), outcome=outcome, reason=reason)
        self._steps = []
        self.device.give_back()
        self._audit("schedule.end", state=outcome, why=reason, scheduled_by=job.by.get("who", ""))
        if job.every and outcome != "stopped":
            return self._ran(job, ran)
        self.say(f"job {outcome}" + (f": {reason}" if reason else ""))
        self._notice(job, ran)
        self._settle()
        return outcome

    def _next(self, job: record.Record) -> float:
        """Keep the next time of a job that repeats, its run for ``job.at`` being over."""
        window = job.latest - job.at
        at = following(job.at, job.every, window, self.world.clock())
        self.keep(lambda: record.reschedule(self.job, at, at + window, job.every))
        return at

    def _ran(self, job: record.Record, ran: jobs.Run) -> str:
        """Set the next time of a job that repeats, and tell whoever scheduled it when the outcome changed."""
        later = self._next(job)
        self.say(f"run {ran.outcome}" + (f": {ran.reason}" if ran.reason else "") + f"; the next is due {record.when(later)}")
        if ran.outcome != job.side.get("told", "done"):
            if error := self.world.tell(job, ran, later):
                self.say(f"the notice was not sent; it is said at the next run that ends the same way: {error}")
            else:
                self._set(told=ran.outcome)
        self._trim()
        self._settle()
        return "waiting"

    def _trim(self) -> None:
        with contextlib.suppress(OSError):
            if (record.folder(self.job) / "log").stat().st_size > LOG_MOST:
                newer = record.log_tail(self.job, LOG_MOST // 2).encode()
                self._log.truncate(0)
                self._log.write(newer)

    def _settle(self) -> None:
        """Stay until the record holds everything of an ended run, for `SETTLE_S` at most."""
        until = self.world.clock() + SETTLE_S
        while self._owed and self.world.clock() < until:
            self.world.sleep(POLL_S)
            self.keep()
        if self._owed:
            warn(f"the end of job with a schedule {self.job} was never written to its record")

    def _notice(self, job: record.Record, ran: jobs.Run | None = None) -> None:
        if job.notice.get("sent"):
            return
        error = self.world.tell(job, ran or job.current, 0.0)
        now = self.world.clock()
        self._set(notice={"sent": 0.0 if error else now, "tried": now, "error": error})
        if error:
            self.say(f"the notice was not sent and will be tried again: {error}")


def _stopped(signum: int, _frame: Any) -> None:
    raise SystemExit(128 + signum)


def _take_up(job: str) -> None:
    """Say in the job's record that this process holds it, and run in the environment the job was scheduled in."""
    holder = {"pid": os.getpid(), "started": procscan.started_at(os.getpid()), "python": sys.executable, "at": time.time()}
    try:
        found = record.update(job, lambda side: side.update(runner=holder))
    except OSError as why:
        warn(f"this process could not be recorded as holding {job}: {why}")
        found = record.load(job)
    taken = spawn.adopted((found.side.get("env") if found else None) or {}, os.environ)
    os.environ.clear()
    os.environ.update(taken)


def hold(job: str) -> int:
    """Hold and drive job ``job`` as its process; 0 when another process holds it already."""
    kept = spawn.environment()
    kept.update({name: os.environ[name] for name in ("PYTHONPATH",) if os.environ.get(name)})
    os.environ.clear()
    os.environ.update(kept)
    if why := who.refused_here():
        say(why)
        return 1
    signal.signal(signal.SIGTERM, _stopped)
    while True:
        if record.recordless(record.folder(job)):   # before the lock, which would make the folder again
            say(f"the record of {job} is gone, so its process ends")
            return 0
        try:
            with only_one(record.folder(job) / record.RUNNER_LOCK, wait=False, note="job with a schedule", announce=say):
                _take_up(job)
                outcome = Runner(job).run()
        except Busy:
            say(f"another process holds {job}")
            return 0
        except record.Refused as why:   # gone or no longer to be trusted since it was looked at: nothing is left to hold
            say(f"the process of {job} ends: {why}")
            return 0
        except OSError as why:  # a full disk, say: the job keeps its process, which looks again
            warn(f"the process of {job} could not go on, and tries again: {why}")
            time.sleep(POLL_S)
            continue
        if outcome != "handover" or spawn.handover(job):
            return 0
        say(f"the successor did not take {job}; this process keeps it")
