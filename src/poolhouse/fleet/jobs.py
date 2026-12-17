"""The daemon's work queue: the jobs of its store (`poolhouse.jobs`, at ``<files>/jobs``) as `Live` holds them, and the `JobRunner` that owns
their processes."""

from __future__ import annotations

import contextlib
import os
import secrets
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from poolhouse import jobs as runner, maintenance
from poolhouse.credentials import child_environment
from poolhouse.log import say
from poolhouse.studio_launch import FD_ENV, LaunchBroken

from . import job_exit, runtime_paths
from .environment import Environment, provide
from .job_records import Records, ownership, owns, process_started
from .studio_worker_launch import LaunchProof


class DaemonError(RuntimeError):
    pass


INTERRUPTION = "interruption: "
"""What the reason of a run that ended `failed` for want of an outcome begins with (`poolhouse.jobs` settles an abandoned run the same way):
the job `broke` (a restart, a process that vanished) and nobody wrote how it ended."""
REQUEUED = "requeued: stopped so that the daemon could restart, and it waits for a slot again"
"""The reason of the run that ended `stopped` and put its job back in the queue: the job is `queued` again, not `stopped`."""
ENDED = ("done", "failed", "stopped")
JOB_FIELDS = ("kind", "env", "by", "confined", "submitted_at", "home")
RUN_FIELDS = ("state", "pid", "process_started", "recovery_note", "capacity_held", "returncode", "started_at", "finished_at", "log")


class Live:
    """A job of the daemon's store together with its latest run, as the runner holds it: there is no record of its own, only the one
    `poolhouse.jobs.Job` (what to run, where, who asked) and the one `poolhouse.jobs.Run` (how far it got), and `JobRunner.record` writes both
    back. What the daemon calls a job's state is read off that run: no run, or one that was put back in the queue, is ``queued``; a run
    with no outcome is ``launching`` or ``preparing`` until it has a process, then ``running``; an outcome is ``done``, ``failed`` or
    ``stopped``, and a ``failed`` one whose reason began with `INTERRUPTION` has ``broke``. Setting a state or a
    process field changes the run (a new run when the latest one has ended and the job starts again), so a job that is restarted has more
    runs, not more records."""

    def __init__(self, id: str, name: str, argv: Iterable[str], cwd: str, **fields: Any) -> None:
        """A job that has not run: ``fields`` name what else is known, as keywords: of the job its ``kind`` (default `command`), ``env``,
        ``by``, ``confined``, ``submitted_at`` and the ``home`` of its store, and of its latest run ``state``, ``pid``, ``process_started``,
        ``recovery_note``, ``capacity_held``, ``returncode``, ``started_at``, ``finished_at`` and ``log``."""
        if unknown := sorted(set(fields) - set(JOB_FIELDS) - set(RUN_FIELDS)):
            raise TypeError(f"a job has no {unknown[0]}")
        self.job = runner.Job(kind=fields.get("kind", "command"), argv=tuple(str(a) for a in argv), name=name, cwd=cwd,
                              env=dict(fields.get("env") or {}), requester=fields.get("by", ""), confined=bool(fields.get("confined")), id=id,
                              created=runner.stamp(fields.get("submitted_at") or time.time()),
                              home=Path(fields["home"]) if fields.get("home") else Path())
        self.run: runner.Run | None = None
        for field in RUN_FIELDS:   # the state first: it makes the run the rest are changes to
            if field in fields:
                setattr(self, field, fields[field])

    @classmethod
    def restore(cls, job: runner.Job, run: runner.Run | None) -> Live:
        """The job ``job`` of the store with its latest run ``run`` (None when it has not run)."""
        live = object.__new__(cls)
        live.job, live.run = job, run
        return live

    # -- what is in the job
    id = property(lambda self: self.job.id)
    name = property(lambda self: self.job.name, lambda self, value: self._amend(name=value))
    argv = property(lambda self: list(self.job.argv), lambda self, value: self._amend(argv=tuple(str(a) for a in value)))
    cwd = property(lambda self: self.job.cwd, lambda self, value: self._amend(cwd=value))
    env = property(lambda self: self.job.env, lambda self, value: self._amend(env=dict(value)))
    by = property(lambda self: self.job.requester, lambda self, value: self._amend(requester=value))
    """Who asked: the member device's fingerprint and, when it said so, the agent behind the request."""
    confined = property(lambda self: self.job.confined, lambda self, value: self._amend(confined=bool(value)))
    """Whether it runs in the box another device's job runs in (`isolation.member_box`); such a job is never started without one."""
    submitted_at = property(lambda self: runner.epoch(self.job.created), lambda self, value: self._amend(created=runner.stamp(value)))

    def _amend(self, **changes: Any) -> None:
        self.job = replace(self.job, **changes)

    # -- what is in the latest run
    def _change(self, **changes: Any) -> None:
        """Change the latest run; a job that has none gets one only for a value that says something (a process, a log, a note)."""
        if self.run is None:
            if not any(value for value in changes.values()):
                return
            self.run = self._fresh()
        self.run = replace(self.run, **changes)

    def _fresh(self, phase: str = "") -> runner.Run:
        """The next run of this job, begun now: the number after the latest's."""
        return runner.Run(job=self.id, number=self.run.number + 1 if self.run else 1, started=runner.stamp(time.time()), phase=phase,
                          home=self.job.home)

    @property
    def state(self) -> str:
        run = self.run
        if run is None:
            return "queued"
        if run.outcome:
            if run.outcome == "stopped" and run.reason == REQUEUED:
                return "queued"
            return run.outcome
        return run.phase or "running"

    @state.setter
    def state(self, value: str) -> None:
        run, now = self.run, runner.stamp(time.time())
        if value == "queued":
            if run is not None:
                self.run = replace(run, ended=run.ended or now, outcome="stopped", reason=REQUEUED, phase="")
        elif value in ("launching", "preparing", "running"):
            phase = "" if value == "running" else value
            self.run = self._fresh(phase) if run is None or run.outcome else replace(run, phase=phase)
        elif value in ENDED:
            note = self.recovery_note
            run = run or self._fresh()
            self.run = replace(run, ended=run.ended or now, outcome=value, phase="", reason=note)
        else:
            raise ValueError(f"{value!r} is not a state of a job")

    @property
    def pid(self) -> int | None:
        return (self.run.pid or None) if self.run else None

    @pid.setter
    def pid(self, value: int | None) -> None:
        self._change(pid=int(value or 0))

    @property
    def process_started(self) -> float | None:
        return (self.run.process_started or None) if self.run else None

    @process_started.setter
    def process_started(self, value: float | None) -> None:
        self._change(process_started=float(value or 0.0))

    @property
    def recovery_note(self) -> str:
        reason = self.run.reason if self.run else ""
        return "" if reason == REQUEUED else reason.removeprefix(INTERRUPTION)

    @recovery_note.setter
    def recovery_note(self, value: str) -> None:
        self._change(reason=(INTERRUPTION if self.broke else "") + (value or ""))

    @property
    def broke(self) -> bool:
        """Whether the run ended ``failed`` for want of an outcome (a restart, a process that vanished): what was written is why, not how."""
        return bool(self.run and self.run.outcome == "failed" and self.run.reason.startswith(INTERRUPTION))

    def break_off(self) -> None:
        """End the job ``failed`` as one that broke, keeping the note."""
        self.state = "failed"
        self._change(reason=INTERRUPTION + self.recovery_note)

    @property
    def capacity_held(self) -> bool:
        return self.run.capacity_held if self.run else False

    @capacity_held.setter
    def capacity_held(self, value: bool) -> None:
        self._change(capacity_held=bool(value))

    @property
    def returncode(self) -> int | None:
        return self.run.returncode if self.run else None

    @returncode.setter
    def returncode(self, value: int | None) -> None:
        self._change(returncode=value)

    @property
    def log(self) -> str:
        """Where its output goes, when that is not the runner's own ``job.log``: a bench job started with ``--detach`` writes under the
        bench's home, and the runner reads that."""
        return self.run.log if self.run else ""

    @log.setter
    def log(self, value: str) -> None:
        self._change(log=str(value or ""))

    @property
    def started_at(self) -> float | None:
        """When its process began; None while it has none."""
        run = self.run
        return runner.epoch(run.started) if run and (run.pid or run.returncode is not None) and not run.phase else None

    @started_at.setter
    def started_at(self, value: float | None) -> None:
        if value:
            self._change(started=runner.stamp(value))

    @property
    def finished_at(self) -> float | None:
        return (runner.epoch(self.run.ended) or None) if self.run and self.run.ended else None

    @finished_at.setter
    def finished_at(self, value: float | None) -> None:
        self._change(ended=runner.stamp(value) if value else "")

    def public(self) -> dict[str, Any]:
        """The view clients see. A launch in progress is still waiting from where they stand;
        the durable record keeps the exact state."""
        state = self.state
        d = {"id": self.id, "name": self.name, "argv": self.argv, "cwd": self.cwd, "state": "queued" if state == "launching" else state,
             "pid": self.pid, "process_started": self.process_started, "recovery_note": self.recovery_note,
             "capacity_held": self.capacity_held, "returncode": self.returncode, "submitted_at": self.submitted_at,
             "started_at": self.started_at, "finished_at": self.finished_at, "env": dict(self.env), "log": self.log, "by": self.by,
             "confined": self.confined}
        if self.started_at:
            end = self.finished_at or time.time()
            d["elapsed_s"] = round(end - self.started_at, 1)
        return d


class JobRunner:
    """Runs jobs, ``slots`` at a time, and owns their processes."""

    def __init__(self, root: Path, files_root: Path | None = None, *,
                 slots: int = 1, gate: Callable[[], tuple[bool, str]] | None = None,
                 environment: Environment | None = None) -> None:
        if slots < 1:
            raise DaemonError(f"slots must be at least 1, got {slots}")
        self.root = root
        self.files_root = Path(files_root) if files_root is not None else runtime_paths.files_root(root)
        self.gate = gate
        self.studio_gate = None
        self.studio_device_gate = None
        self.studio_launch_context = None
        self._studio_workers = {}
        self._studio_proof_lock = threading.RLock()
        self.environment = environment
        self.slots = slots
        self.jobs: dict[str, Live] = {}
        self._queue: list[str] = []
        self._running: dict[str, subprocess.Popen] = {}
        self._ends: dict[str, Callable[[], None]] = {}
        """What ends every process of a running boxed job."""
        self._adopted: set[str] = set()
        self._starting: set[str] = set()
        self._recovered: set[str] = set()
        self._uncertain: set[str] = set()
        self._settled: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._held_because = ""
        self._boxes: dict[str, Any] = {}
        """The `isolation.member_box.Confined` start of each confined job not yet started; held in memory only, so a restart starts none."""
        self._records = Records(runtime_paths.runner_store(self.files_root))
        with contextlib.ExitStack() as cleanup:
            cleanup.callback(self._records.close)
            self._restore()
            self._spawn(slots)
            cleanup.pop_all()

    def _restore(self):
        for stored, last in self._records.load():
            job = Live.restore(stored, last)
            self.jobs[job.id] = job
            if job.state == 'queued' and job.id.startswith('studio-'):
                job.break_off()
                job.recovery_note = 'Studio execution requires renewed authorization after restart.'
                job.finished_at = time.time()
            elif job.state == 'queued' and job.confined:
                job.break_off()
                job.recovery_note = "Another device's job is not started again after a restart; it may ask again."
                job.finished_at = time.time()
            elif job.state == 'queued':
                self._queue.append(job.id)
            elif job.state == 'running' and owns(job):
                self._adopted.add(job.id)
                self._recovered.add(job.id)
            elif self._finished(job):
                pass
            elif job.state in ('launching', 'preparing', 'running'):
                job.capacity_held = ownership(job) is None
                job.break_off()
                job.finished_at = time.time()
                job.recovery_note = 'The prior execution outcome is unknown; the job was not replayed.'
            if job.capacity_held:
                self._uncertain.add(job.id)
            self.record(job)
        self._queue.sort(key=lambda ident: (self.jobs[ident].submitted_at, ident))

    def _finished(self, job):
        """Settle a job whose process is gone from the exit status its own launcher recorded."""
        if job.state not in ('launching', 'running') or ownership(job) is not False:
            return False
        code = job_exit.read(self.job_dir(job.id), job.pid)
        if code is None:
            return False
        job.returncode, job.finished_at = code, time.time()
        job.state = 'done' if code == 0 else 'failed'
        job.capacity_held = False
        job.recovery_note = 'The job finished while the daemon was restarting; its exit code was recovered.'
        return True

    def _reconcile(self):
        for ident in list(self._recovered):
            job = self.jobs[ident]
            saved = Live.restore(*self._records.read(ident))
            if saved.state in ENDED:
                job.job, job.run = saved.job, saved.run
                self._recovered.discard(ident)
            elif job.state == 'running' and not owns(job) and self._finished(job):
                self._recovered.discard(ident)
                self.record(job)
            elif job.state == 'running' and not owns(job):
                job.capacity_held = ownership(job) is None
                if job.capacity_held:
                    self._uncertain.add(ident)
                job.break_off()
                job.finished_at = time.time()
                job.recovery_note = 'The recovered process exited without a durable terminal outcome.'
                self.record(job)

    def _spawn(self, upto: int) -> None:
        while len(self._threads) < upto:
            index = len(self._threads)
            worker = threading.Thread(target=self._run_loop, args=(index,), daemon=True,
                                      name=f"jobrunner-{index}")
            self._threads.append(worker)
            worker.start()

    def set_slots(self, slots: int) -> int:
        """Change how many jobs run at once, without a restart."""
        if slots < 1:
            raise DaemonError(f"slots must be at least 1, got {slots}")
        self.slots = slots
        self._spawn(slots)
        self._wake.set()
        return slots

    # -- state, under the lock -------------------------------------------
    def status(self) -> dict[str, Any]:
        """Capacity and what is on it. Taken under the lock, because a placement loop"""
        with self._lock:
            self._reconcile()
            running = sorted({*self._running, *self._starting, *self._uncertain, *(j for j in self._adopted
                                                 if self.jobs[j].state == "running")})
            return {"slots": self.slots, "free": 0 if self._uncertain else max(0, self.slots - len(running)),
                    "busy": bool(running), "running": running,
                    "queued": len(self._queue)}

    def snapshot(self) -> list[dict[str, Any]]:
        """Every job's public view. Copied under the lock -- iterating ``self.jobs``"""
        with self._lock:
            self._reconcile()
            return [j.public() for j in list(self.jobs.values())]

    # -- paths -----------------------------------------------------------
    def job_dir(self, job_id: str) -> Path:
        return runtime_paths.runner_store(self.files_root) / job_id

    def log_path(self, job_id: str) -> Path:
        job = self.jobs.get(job_id)
        if job is not None and job.log:
            return Path(job.log)
        return self.job_dir(job_id) / "job.log"

    def hold(self, job: Live) -> Live:
        """List a job some other process will own once it starts, as ``preparing``, so it
        is polled and stopped like any other until `adopt` takes it in."""
        job.submitted_at = job.submitted_at or time.time()
        job.state = "preparing"
        self.job_dir(job.id).mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.jobs[job.id] = job
            self._adopted.add(job.id)
        self.record(job)
        return job

    def adopt(self, job: Live) -> Live:
        """Take in a job some other process owns -- a bench started detached, whose pid
        and log are known -- so it is listed, polled and stopped like one of ours; a job
        `stop` ended while it was preparing stays stopped and its pid is stopped.

        Whoever adopts it settles it: the runner has no ``Popen`` to wait on, so the
        adopter watches the pid and calls `record` with the state it ended in.
        """
        if not job.pid:
            raise DaemonError("an adopted job needs the pid of the process that owns it")
        job.submitted_at = job.submitted_at or time.time()
        job.started_at = job.started_at or time.time()
        job.process_started = process_started(job.pid)
        self.job_dir(job.id).mkdir(parents=True, exist_ok=True)
        with self._lock:
            stopped = job.state == "stopped"
            if not stopped:
                job.state = "running"
            self.jobs[job.id] = job
            self._adopted.add(job.id)
        if owns(job):
            job.capacity_held = False
            self._uncertain.discard(job.id)
        if stopped and owns(job):
            with contextlib.suppress(OSError):
                runner.stop_group(job.pid)
        self.record(job)
        return job

    def record(self, job: Live) -> None:
        """Write a job's public view beside its log, as `_run_one` does on every change."""
        self._records.write(job)

    # -- submission ------------------------------------------------------
    def submit(self, name: str, argv: Iterable[str], cwd: str,  # noqa: PLR0913 - one keyword per choice
               env: dict[str, str] | None = None, *, job_id: str | None = None, by: str = "",
               confine: Callable[[str], Any] | None = None) -> Live:
        """Queue ``argv`` to run in ``cwd``. ``by`` is who asked (`Live.by`). ``confine``, given the new job's id, makes the box it runs in
        (`isolation.member_box.confine`): the job is then started with that box's command and environment alone, never without it."""
        argv = [str(a) for a in argv]
        if not argv:
            raise DaemonError("empty argv")
        job_id = job_id or f"{int(time.time())}-{secrets.token_hex(3)}"
        if not job_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in job_id):
            raise DaemonError("invalid job identity")
        job = Live(id=job_id, name=name or argv[0], argv=argv, cwd=cwd, submitted_at=time.time(), by=by, confined=confine is not None,
                   env={str(k): str(v) for k, v in (env or {}).items()}, home=self._records.directory)
        with self._lock:
            if prior := self.jobs.get(job_id):
                if (prior.argv, prior.cwd, prior.env, prior.by, prior.confined) != (job.argv, job.cwd, job.env, job.by, job.confined):
                    raise DaemonError("job identity already names a different execution")
                return prior
            if self._stop.is_set() or self._records.fd is None:
                raise DaemonError('the Fleet runner is frozen; submit to its active replacement')
            if confine is not None:
                self._boxes[job_id] = confine(job_id)
            self.record(job)
            self.jobs[job_id] = job
            self._queue.append(job_id)
        self._wake.set()
        return job

    def label(self, job: Live, by: str) -> Live:
        """Record who asked for ``job``, unless it already says."""
        if by and not job.by:
            job.by = by
            self.record(job)
        return job

    def stop(self, job_id: str, *, grace_s: float = 30.0) -> Live:
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise DaemonError(f"unknown job {job_id}")
            if job_id in self._uncertain:
                raise DaemonError('this launch that broke off requires verified process recovery before releasing capacity')
            if job.state == "queued":
                self._queue.remove(job_id)
                self._boxes.pop(job_id, None)
                job.state = "stopped"
                job.finished_at = time.time()
                self.record(job)
                return job
            proc = self._running.get(job_id)
            adopted = job_id in self._adopted
        if proc is None:
            with self._lock:
                preparing = adopted and job.state == "preparing"
                if preparing:
                    job.state = "stopped"
            if preparing:
                job.finished_at = time.time()
                self.record(job)
            if adopted and job.state == "running" and job.pid and owns(job):
                # By pid, never by name: the bench turns the signal into an exit that
                # takes its served model down, and nobody else's server with it. It is
                # asked first and given the grace, and its process group ends with it.
                with contextlib.suppress(OSError):
                    runner.stop_group(job.pid, grace_s=grace_s)
                job.state = "stopped"
                job.finished_at = time.time()
                self.record(job)
            return job
        # The job's process group ends as one unit: its leader is asked first (SIGTERM, or on Windows
        # a CTRL_BREAK_EVENT aimed at the group, the one thing there a checkpointing loop can catch),
        # then everything still in the group is killed.
        runner.stop_group(proc, grace_s=grace_s)
        job.state = "stopped"
        self.record(job)
        return job

    def reauthorize_studio(self, job_id: str, *, confine: Callable[[str], Any] | None = None) -> Live:
        """Requeue a Studio child whose durable record proves it never launched."""
        with self._lock:
            job = self.jobs[job_id]
            if (not job.id.startswith("studio-") or not job.broke or job.pid is not None
                    or job.recovery_note != "Studio execution requires renewed authorization after restart."):
                raise DaemonError("The prior child outcome is uncertain; it cannot be replayed.")
            if job.confined:
                if confine is None:
                    raise DaemonError("another device's work starts only in its box, and none was made for it")
                self._boxes[job_id] = confine(job_id)
            job.state, job.recovery_note, job.finished_at = "queued", "", None
            self.record(job)
            self._queue.append(job.id)
        self._wake.set()
        return job

    # -- the loop --------------------------------------------------------
    def _run_loop(self, index: int = 0) -> None:
        while not self._stop.is_set():
            if index >= self.slots:
                time.sleep(0.5)
                continue
            self._wake.wait(timeout=1.0)
            self._wake.clear()
            if self.gate is not None:
                allowed, why = self.gate()
                self._holding(why if not allowed else "")
                if not allowed:
                    continue
            with self._lock:
                self._reconcile()
                busy = len(self._running) + len(self._starting) + len(self._uncertain) + sum(self.jobs[ident].state == "running" for ident in self._adopted)
                if self._stop.is_set() or self._uncertain or busy >= self.slots or not self._queue:
                    continue
                job_id = self._queue.pop(0)
                job = self.jobs[job_id]
                if job_id.startswith("studio-") and any(other.id != job_id and other.state in {"launching", "running", "preparing"}
                                                        for other in self.jobs.values()):
                    self._queue.insert(0, job_id)
                    continue
                admission = self.studio_device_gate if job_id.startswith("studio-remote-") else self.studio_gate
                if job_id.startswith("studio-") and (admission is None or not admission(job)):
                    job.break_off()
                    job.recovery_note = "Studio execution requires renewed authorization after restart."
                    job.finished_at = time.time()
                    self.record(job)
                    continue
                self._starting.add(job_id)
                job.state = "launching"
                self.record(job)
            self._run_one(job)

    def _holding(self, why: str) -> None:
        """Say, once each time it changes, why queued work is waiting. A job that sits
        queued with no word from the daemon looks like a hang, and its log -- not the
        gate's return value, which nobody sees -- is where a person goes to find out."""
        with self._lock:
            waiting = len(self._queue)
            if why and not waiting:
                return
            if why == self._held_because:
                return
            self._held_because = why
        say(f"  holding {waiting} queued job(s): {why}" if why
            else "  taking queued work again", flush=True)

    def _environment(self, job):
        env = {**child_environment(), **job.env, "PYTHONUNBUFFERED": "1",
               "POOLHOUSE_JOB_ID": job.id,
               "POOLHOUSE_JOB_DIR": str(self.job_dir(job.id)),
               "POOLHOUSE_FILES_ROOT": str(self.files_root),
               "POOLHOUSE_OUT": str(self.job_dir(job.id) / "out")}
        if self.environment is not None and self.environment.exists:
            env["POOLHOUSE_PYTHON"] = str(self.environment.python)
            env["PYTHONDONTWRITEBYTECODE"] = "1"  # the compute inventory refuses any file the app did not install
            env["PATH"] = os.pathsep.join(
                [str(self.environment.python.parent), env.get("PATH", "")])
        env.pop(FD_ENV, None)
        return env

    def verify_studio_worker(self, job_id, pid, started, permit_id, request_id):
        with self._studio_proof_lock:
            proof = self._studio_workers.get(job_id)
        if proof is None or self.studio_launch_context is None:
            return False
        job = self.jobs.get(job_id)
        if job is None or job.state != 'running' or self._stop.is_set():
            return False
        try:
            return proof.verifies(pid, started, permit_id, request_id,
                                  lambda: self._current_studio_context(job)) is True
        except (OSError, ValueError, PermissionError):
            return False

    def _current_studio_context(self, job):
        if (self._stop.is_set() or job.state != 'running'
                or self._running.get(job.id) is None or not owns(job)):
            raise LaunchBroken('Studio worker launch is no longer current')
        return self.studio_launch_context(job)

    def _launch(self, job, fh, env):
        """Start the job's process and checkpoint its ownership, or None when admission is frozen."""
        try:
            context = self.studio_launch_context(job) if self.studio_launch_context else None
            proof = LaunchProof(job.id, context) if context is not None else None
        except (OSError, ValueError) as exc:
            raise LaunchBroken('Studio worker authorization is unavailable') from exc
        try:
            return self._launch_process(job, fh, env, proof)
        finally:
            if proof:
                proof.close()

    def _launch_process(self, job, fh, env, proof):
        with self._lock:
            if self._stop.is_set():
                if proof:
                    proof.close()
                return None
            job.state = 'launching'
            self.record(job)
            self._settled[job.id] = threading.Event()
            job_exit.clear(self.job_dir(job.id))
            argv, start = job.argv, None
            if job.confined:
                # The exit is recorded outside the box, in the runner's own folder, which the job does not write.
                start = self._boxes.pop(job.id, None)
                if start is None:
                    raise LaunchBroken("another device's job starts only in its box, and this one has none")
                try:
                    argv, env = start.wrap(job.argv), start.env
                except RuntimeError as exc:   # no box can be made here now
                    raise LaunchBroken(f"another device's job starts only in its box: {exc}") from None
            popen = partial(runner.launch, job_exit.command(self.job_dir(job.id), argv, setup=proof.setup() if proof else ''),
                            log=fh, env=env, cwd=job.cwd or None, **({'pass_fds': proof.descriptors} if proof else {}))
            if start is None:
                proc = popen()
            else:
                proc, self._ends[job.id] = start.started(popen)
            self._starting.discard(job.id)
            self._running[job.id] = proc
            job.state = "running"
            job.pid = proc.pid
            job.process_started = process_started(proc.pid)
            job.started_at = time.time()
            self.record(job)
        if proof:
            try:
                def register(value):
                    with self._studio_proof_lock:
                        self._studio_workers[job.id] = value
                proof.admit(proc, lambda: self._current_studio_context(job), register)
            except (OSError, ValueError) as exc:
                proof.close()   # the wrapper waits on the handshake until its end is closed: it cannot leave before
                runner.stop_group(proc)
                raise LaunchBroken('Studio worker launch admission broke off') from exc
            finally:
                proof.close()
        return proc

    @staticmethod
    def _end_after_error(job: Live, exc: Exception, outcome: str) -> None:
        """End ``job`` after an error of its launch: ``broke`` when the launch itself was cut off, else with ``outcome``."""
        if isinstance(exc, LaunchBroken):
            job.break_off()
        else:
            job.state = outcome

    @maintenance.reading
    def _run_one(self, job: Live) -> None:
        log = self.log_path(job.id)
        log.parent.mkdir(parents=True, exist_ok=True)
        env = self._environment(job)
        try:
            program = Path(job.argv[0])
            managed = (program.name in {"python", "python3", "python.exe"}
                       or program.name.startswith("poolhouse-")
                       or (self.environment is not None and program == self.environment.python))
            if self.environment is not None and managed:
                provide(self.environment, ["core"], self.environment.require_current_runtime)
            with log.open("ab") as fh:
                # Started by `runner.launch`: its own process group, so a stop reaches this job and nothing beside it.
                proc = self._launch(job, fh, env)
                if proc is None:
                    return
                rc = proc.wait()
                recorded = job_exit.read(self.job_dir(job.id), proc.pid)
                rc = rc if recorded is None else recorded
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if proc := self._running.get(job.id):
                if not isinstance(exc, LaunchBroken):
                    self._stop.set()
                job.recovery_note = ('Studio worker launch broke off; reconcile before resuming.'
                                     if isinstance(exc, LaunchBroken) else
                                     'Process ownership checkpoint failed; admission is frozen.')
                with log.open('a') as failure_log:
                    failure_log.write(f'ownership checkpoint failed: {exc}\n')
                job.returncode = proc.wait()
                self._end_after_error(job, exc, 'done' if job.returncode == 0 else 'failed')
            else:
                self._end_after_error(job, exc, "failed")
                job.returncode = -1
                log.write_text(f"failed to start: {exc}\n")
        else:
            job.returncode = rc
            if job.state != "stopped":
                job.state = "done" if rc == 0 else "failed"
        finally:
            if end := self._ends.pop(job.id, None):
                end()   # a boxed job that left its process group ends with the job too
            with self._studio_proof_lock:
                self._studio_workers.pop(job.id, None)
            if job.id in self._running or not self._stop.is_set():
                job.finished_at = time.time()
                with self._lock:
                    self._running.pop(job.id, None)
                    self._starting.discard(job.id)
                    self.record(job)
                if settled := self._settled.get(job.id):
                    settled.set()
            self._wake.set()

    def stop_running(self, *, grace_s: float = 30.0) -> list[str]:
        """TERM everything in flight and put it back on the queue."""
        with self._lock:
            running = list(self._running)
        for job_id in running:
            job = self.jobs.get(job_id)
            try:
                self.stop(job_id, grace_s=grace_s)
            except DaemonError:
                continue
            settled = self._settled.get(job_id)
            if job is not None and settled and settled.wait(timeout=5):
                job.state = "queued"
                job.pid = job.returncode = job.process_started = None
                job.started_at = job.finished_at = None
                self.record(job)
                with self._lock:
                    self._queue.insert(0, job_id)
        self._wake.set()
        return running

    def checkpoint_restart(self) -> dict[str, int]:
        """Freeze execution and persist process ownership without stopping child processes."""
        with self._lock:
            original_queue = list(self._queue)
            original_states = {ident: self.jobs[ident].state for ident in self._starting}
            with contextlib.ExitStack() as rollback:
                rollback.callback(self._restore_checkpoint, original_queue, original_states)
                for ident in self._starting:
                    if ident not in self._running:
                        self.jobs[ident].state = 'queued'
                        if ident not in self._queue:
                            self._queue.append(ident)
                for job in self.jobs.values():
                    self.record(job)
                self._stop.set()
                rollback.pop_all()
            running = len(self._running) + len(self._uncertain) + sum(self.jobs[ident].state == 'running'
                                               for ident in self._adopted)
            return {'queued': len(self._queue), 'running': running}

    def _restore_checkpoint(self, queue, states):
        self._queue = queue
        for ident, state in states.items():
            self.jobs[ident].state = state

    def shutdown(self) -> None:
        with self._lock:
            self._stop.set()
            self._records.close()
        self._wake.set()
