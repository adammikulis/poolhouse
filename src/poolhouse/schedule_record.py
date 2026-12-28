"""The jobs with a schedule of this account as they are kept, read by `poolhouse schedule`, a job's own process and the page.

Each is a `poolhouse.jobs.Job` (kind ``sequence``) in a store under ``<state>/schedule`` this account's alone, its ``schedule`` saying when
it starts (``at``, ``latest``, ``every``): ``job.json`` (the job), ``runs/<n>.json`` (one run for each time it was due, its steps what each
came to; a time that passed is a `failed` run whose reason begins ``missed: ``, a cancel a `stopped` one), ``schedule.json`` (who asked,
the parsed steps, the code copy, the notice, the process that holds it, why it waits), ``log``, ``work`` and the files copied in. A stored
job is a command that runs later, so a record or folder another account can write, a link, or another account's file is never read.

Nothing is kept twice: what a job is doing is read off its runs (`Record.state`). It is ``waiting`` until its process finds the device free
between ``at`` and ``latest``, ``running`` while a run is open, then as that run ended (`jobs.OUTCOMES`); a job with ``every`` (seconds)
is ``waiting`` again after each run, until it is cancelled. Who may create one is `poolhouse.schedule.who`'s; this module only keeps them.
"""

from __future__ import annotations

import re
import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from poolhouse import accountroots, caller, jobs as store, private_path
from poolhouse.files import read_json, versioned, write_json
from poolhouse.lock import held_by, only_one
from poolhouse.platform import private_dir, private_file

__all__ = ["FOLDER", "ID", "MISSED", "RUNNER_LOCK", "SKIPPED", "UNTAKEN", "Record", "Refused", "alive", "cancel", "create", "delete",
           "due", "end_waiting", "folder", "interpreters", "jobs", "load", "locked", "log_tail", "need", "period", "prune", "recordless",
           "reschedule", "results", "root", "update", "view", "when"]

ID = re.compile(r"s-\d{8}-[0-9a-f]{8}")
RUNNER_LOCK = "runner.lock"
"""Held by the one process that waits for and runs a job, so a job never has two and a dead one is seen to be gone."""
LOG_TAIL = 16_000
RUNS = 20
"""How many past runs of a job that repeats are shown."""
EXTRA = "schedule.json"
FOLDER = "schedule"
"""The folder of a state root that holds the jobs."""
MISSED = "missed: "
"""How the reason of a run begins when its time passed without a start."""
UNTAKEN = "no process took it"
"""How the reason of a run begins when no process took the job: that ends the job, one that repeats too."""
SKIPPED = "skipped: "
"""How what is said of a step that was passed over begins."""
KEEP_ENDED = 30
"""How many ended jobs are kept, newest first, for `prune`."""


class Refused(ValueError):
    """A stored job that may not be read or run, with the reason."""


def root() -> Path:
    """Where the jobs are kept: under the state a person owns and an agent must not redirect (`poolhouse.accountroots.guarded`)."""
    return accountroots.guarded(FOLDER)


def folder(job: str) -> Path:
    """The folder of job ``job``; `Refused` for anything that is not a job's id."""
    if not ID.fullmatch(str(job)):
        raise Refused(f"{str(job)[:60]!r} is not the id of a job with a schedule")
    return root() / job


def _private(path: Path) -> None:
    if why := private_path.problem(path):
        raise Refused(f"{path} {why}; a job with a schedule is read only from files this account alone can write")


def locked():
    """The lock under which a record is read and written again, so that nobody writes between."""
    top = root()
    top.mkdir(parents=True, exist_ok=True)
    private_dir(top)
    return only_one(top / ".lock", timeout=30.0, announce=lambda _line: None)


def _schedule(at: float, latest: float, every: float) -> str:
    return f"at={float(at)!r} latest={float(latest)!r} every={float(every)!r}"


def _times(schedule: str) -> tuple[float, float, float]:
    words = dict(word.split("=", 1) for word in schedule.split())
    return float(words["at"]), float(words["latest"]), float(words["every"])


def due(run: store.Run) -> float:
    """When ``run`` was to start."""
    return run.due or store.epoch(run.started)


def results(run: store.Run | None) -> list[dict[str, Any]]:
    """What each step of ``run`` came to, in order: ``state`` (running, ok, failed or skipped), ``why`` and ``seconds``."""
    out = []
    for step in run.steps if run else ():
        skipped = step.outcome == "done" and step.reason.startswith(SKIPPED)
        state = "skipped" if skipped else {"": "running", "done": "ok"}.get(step.outcome, "failed")
        seconds = round(max(store.epoch(step.ended) - store.epoch(step.started), 0.0), 1) if step.ended else 0
        out.append({"state": state, "why": step.reason.removeprefix(SKIPPED) if skipped else step.reason, "seconds": seconds})
    return out


@dataclass(frozen=True)
class Record:
    """A job with a schedule: the job, what is kept beside it (``schedule.json``) and its runs. ``problem`` says why it may not be trusted."""

    job: store.Job
    side: dict[str, Any] = field(default_factory=dict)
    runs: tuple[store.Run, ...] = ()
    problem: str = ""

    @property
    def id(self) -> str:
        return self.job.id

    @property
    def name(self) -> str:
        return self.job.name

    @property
    def at(self) -> float:
        return 0.0 if self.problem else _times(self.job.schedule)[0]

    @property
    def latest(self) -> float:
        return 0.0 if self.problem else _times(self.job.schedule)[1]

    @property
    def every(self) -> float:
        return 0.0 if self.problem else _times(self.job.schedule)[2]

    @property
    def created(self) -> float:
        return store.epoch(self.job.created)

    @property
    def steps(self) -> list[dict[str, Any]]:
        return self.side.get("steps") or []

    @property
    def by(self) -> dict[str, Any]:
        return self.side.get("by") or {}

    @property
    def notice(self) -> dict[str, Any]:
        return self.side.get("notice") or {}

    def _ends(self, run: store.Run) -> bool:
        """Whether ``run``, which has an outcome, ended the job."""
        return not self.every or run.outcome == "stopped" or run.reason.startswith(UNTAKEN)

    @property
    def current(self) -> store.Run | None:
        """The run in hand: the newest one when it is open or ended the job, None while the job waits for its next time."""
        last = self.runs[-1] if self.runs else None
        return last if last and (not last.outcome or self._ends(last)) else None

    @property
    def history(self) -> tuple[store.Run, ...]:
        return self.runs[:-1] if self.current else self.runs

    @property
    def state(self) -> str:
        if self.problem:
            return "failed"
        current = self.current
        return "waiting" if current is None else current.outcome or "running"

    @property
    def why(self) -> str:
        current = self.current
        return self.problem or (current.reason if current and current.outcome else str(self.side.get("why") or ""))

    @property
    def started(self) -> float:
        return store.epoch(self.current.started) if self.current else 0.0

    @property
    def ended(self) -> float:
        return store.epoch(self.current.ended) if self.current else 0.0


def _save(job: str, side: dict[str, Any]) -> None:
    write_json(folder(job) / EXTRA, versioned(side, store.VERSION))
    private_file(folder(job) / EXTRA)


def create(side: dict[str, Any], *, name: str, times: tuple[float, float, float], prepare: Callable[[Path], None] | None = None) -> Record:
    """Keep a new job that is due at ``times`` (``at``, ``latest``, ``every``) and keeps ``side`` beside it: ``prepare`` fills its folder (copies of its inputs, ``side``'s own fields) before the
    record exists, so a job is never seen half made."""
    job = f"s-{time.strftime('%Y%m%d')}-{secrets.token_hex(4)}"
    with locked():
        where = folder(job)
        where.mkdir()
        private_dir(where)
    made = False
    try:
        for each in ("work", "runs"):
            (where / each).mkdir(mode=0o700)
            private_dir(where / each)
        if prepare is not None:
            prepare(where)
        made = True
    finally:
        if not made:
            shutil.rmtree(where, ignore_errors=True)
    steps = tuple((str(step.get("words") or ""),) for step in side.get("steps") or [])
    stored = store.Job(kind="sequence", id=job, name=name, schedule=_schedule(*times), steps=steps,
                       requester=str((side.get("by") or {}).get("who") or ""), created=store.stamp(time.time()), home=root())
    with locked():
        store.save(stored)
        private_file(where / "job.json")
        _save(job, side)
    return need(job)


def recordless(where: Path) -> bool:
    """Whether the folder ``where`` of a job holds no record: one of its two files is not there. One that cannot be looked at is not taken for gone."""
    for name in ("job.json", EXTRA):
        try:
            (where / name).lstat()
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            return False
    return False


def load(job: str) -> Record | None:
    """The record of ``job``, None when there is none; `Refused` when it may not be trusted."""
    where = folder(job)
    if not (where / "job.json").exists() and not (where / "job.json").is_symlink():
        return None
    for path in (root(), where, where / "job.json", where / EXTRA):
        _private(path)
    refused = Refused(f"the record of {job} is not in the form a job with a schedule is kept in")
    try:
        stored = store.load(job, home=root())
    except FileNotFoundError:
        raise refused from None
    found, side = read_json(where / "job.json", None), read_json(where / EXTRA, None)
    if not isinstance(side, dict) or not isinstance(found, dict) or found.get("version") != store.VERSION or side.get("version") != store.VERSION:
        raise refused
    try:
        _times(stored.schedule)
    except (KeyError, ValueError):
        raise Refused(f"the schedule of {job} is not in the form a job with a schedule is kept in") from None
    runs = store.runs(stored)
    for run in runs:
        _private(where / "runs" / f"{run.number}.json")
    return Record(stored, {key: value for key, value in side.items() if key != "version"}, tuple(runs))


def need(job: str) -> Record:
    """`load`, `Refused` when there is no such job."""
    found = load(job)
    if found is None:
        raise Refused(f"no job with a schedule {job}")
    return found


def jobs() -> list[Record]:
    """Every job, oldest first. One that may not be trusted is listed as failed with the reason, and no process runs it."""
    top = root()
    out = []
    for where in sorted(top.iterdir()) if top.is_dir() else []:
        if not ID.fullmatch(where.name):
            continue
        try:
            record = load(where.name)
        except (Refused, OSError) as why:
            record = Record(store.Job(kind="sequence", id=where.name, created="", home=top), problem=str(why))
        if record is not None:
            out.append(record)
    return sorted(out, key=lambda one: (one.created, one.id))


def update(job: str, change: Callable[[dict[str, Any]], object]) -> Record:
    """``change`` what is kept beside the job (``schedule.json``) with nobody else writing between; the record after."""
    with locked():
        found = need(job)
        change(found.side)
        _save(job, found.side)
    return found


def reschedule(job: str, at: float, latest: float, every: float) -> None:
    """Keep the next time of a job that repeats."""
    with locked():
        store.save(replace(need(job).job, schedule=_schedule(at, latest, every)))
        private_file(folder(job) / "job.json")


def end_waiting(job: str, outcome: str, reason: str, held: Callable[[Record], bool], **said: Any) -> Record:
    """End a job that waits and that ``held`` says no process has, with a run that never started, keeping ``said`` beside it. It is done
    under the store's lock, under which a process that takes the job up starts it, so one of the two sees the other."""
    with locked():
        found = need(job)
        if found.state == "waiting" and not held(found):
            store.never_ran(found.job, outcome, reason, due=found.at)
            _save(job, {**found.side, **said})
    return need(job)


def delete(job: str) -> bool:
    """Remove the record, log and copies of ``job`` once it has ended and no process holds it; whether they were removed."""
    with locked():
        found = load(job)
        if found is None or found.state not in store.OUTCOMES or alive(job):
            return False
        shutil.rmtree(folder(job), ignore_errors=True)
    return True


def prune(keep: int = KEEP_ENDED, *, unsent_days: float = 7.0) -> list[str]:
    """Remove the ended jobs past the newest ``keep``, so a computer that keeps scheduling keeps only so many folders; one whose
    notice is still to be tried (for ``unsent_days`` after it ended) stays, and so does a record that could not be trusted, and the newest record of each job that repeats."""
    now = time.time()
    every = jobs()
    newest = {}   # a job that repeats is its name and folder: its newest record is what remembers that a person cancelled it
    for one in every:
        if one.every:
            newest[(one.name, one.by.get("cwd"))] = one.id
    ended = sorted((one for one in every if one.state in store.OUTCOMES and not one.problem and one.id not in newest.values()
                    and not alive(one.id)), key=lambda one: one.ended)
    owed = lambda one: not one.notice.get("sent") and now - one.ended < unsent_days * 86400   # noqa: E731
    return [one.id for one in ended[: max(0, len(ended) - keep)] if not owed(one) and delete(one.id)]


def alive(job: str) -> bool:
    """Whether a process holds the job, to wait for it or to run it."""
    return bool(held_by(folder(job) / RUNNER_LOCK))


def interpreters() -> list[str]:
    """The interpreters that jobs which have not ended name: each one's bench steps', and that of the process holding it. A
    runtime that holds one of them is not removed (`poolhouse.runtime_store.collect`)."""
    named = []
    for record in jobs():
        if record.state not in store.OUTCOMES:
            named += [str((record.side.get(part) or {}).get("python") or "") for part in ("code", "runner")]
    return [one for one in named if one]


def cancel(job: str, by: str) -> Record:
    """Ask for ``job`` to be cancelled, audited. One that waits with no process ends at once; a process that holds it ends it, and
    stops the step it is running. A job that has ended is left as it ended."""
    if need(job).state not in store.OUTCOMES:
        update(job, lambda side: side.update(cancel={"by": by, "at": time.time()}))
        end_waiting(job, "stopped", f"cancelled by {by}", lambda _found: alive(job))
    record = need(job)
    caller.record("schedule.cancel", job=job, by=by, state=record.state)
    return record


def when(at: float) -> str:
    """``at`` in local time, as a person reads it."""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if at else ""


def period(seconds: float) -> str:
    """How often a job with ``every`` of ``seconds`` runs, "" for one that runs once."""
    if not seconds:
        return ""
    return f"every {seconds / 3600:g}h" if not seconds % 3600 else f"every {seconds / 60:g}m"


def log_tail(job: str, most: int = LOG_TAIL) -> str:
    """The last of what the job's steps printed."""
    try:
        with (folder(job) / "log").open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - most))
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def view(record: Record) -> dict[str, Any]:
    """What a person is shown of a job: its state, when it starts, why it waits and what each step came to."""
    state = record.state
    ended = state in store.OUTCOMES
    held = not ended and alive(record.id)
    why = record.why
    if not ended and not held:
        why = (why + "; " if why else "") + ("no process holds this job now: it is picked up when Poolhouse is open or a "
                                             "`poolhouse schedule` command runs")
    done = results(record.current)
    unrun = {"state": "not run" if ended else "queued", "seconds": 0, "why": ""}
    steps = [{"n": step["n"], "kind": step["kind"], "words": step["words"], **(done[index] if index < len(done) else unrun)}
             for index, step in enumerate(record.steps)]
    runs = [{"n": run.number, "at": due(run), "started": store.epoch(run.started), "ended": store.epoch(run.ended), "state": run.outcome,
             "why": run.reason, "steps": results(run)} for run in record.history[-RUNS:]]
    last = runs[-1] if runs else None
    last_run = f"{last['state']}, due {when(last['at'])}" + (f": {last['why']}" if last["why"] else "") if last else ""
    runner = (record.side.get("runner") or {}) if held else {}
    return {"id": record.id, "name": record.name, "state": state, "why": why, "held": held,
            "every": record.every, "repeats": period(record.every), "last_run": last_run, "runs": runs,
            "holder": {"pid": runner.get("pid"), "python": runner.get("python", "")} if runner else None,
            "at": record.at, "latest": record.latest, "starts": when(record.at), "latest_start": when(record.latest),
            "started": when(record.started), "ended": when(record.ended), "created": when(record.created),
            "by": str(record.by.get("agent") or record.by.get("who") or ""), "steps": steps, "cancel": bool(record.side.get("cancel")),
            "log": str(folder(record.id) / "log"), "notice": record.notice}
