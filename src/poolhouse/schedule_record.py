"""The jobs with a schedule of this account as they are kept, read by `poolhouse schedule`, a job's own process and the page.

Each is a `poolhouse.jobs.Job` (kind ``sequence``) whose ``schedule`` says when it starts (``at``, ``latest``, ``every``), in a store under
``<state>/schedule`` this account's alone: ``job.json`` (the job), ``runs/<n>.json`` (each attempt: one that did not start is a `failed`
run whose reason begins ``missed: ``, a cancelled one a `stopped` run), ``schedule.json`` (who asked, its steps and what each came to,
the notice, the process that holds it), ``log``, ``work`` and the files copied in. A stored job is a command that runs later, so a
record or folder another account can write, a link, or another account's file is never read.

The dict the scheduler and the page work with has a ``state`` read off the runs: ``waiting`` until its process finds the device free
between ``at`` and ``latest``, ``running`` while a run is open, then ``done``, ``failed``, ``missed`` or ``cancelled``; nothing is
deleted when it ends. A job with ``every`` (seconds) repeats: its ended runs are ``runs`` and it is ``waiting`` again until cancelled.
Who may create one is `poolhouse.schedule.who`'s; this module only keeps them.
"""

from __future__ import annotations

import re
import secrets
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import caller, home, jobs as runner, private_path
from poolhouse.files import read_json, versioned, write_json
from poolhouse.lock import held_by, only_one
from poolhouse.platform import private_dir, private_file

__all__ = ["ENDED", "FOLDER", "ID", "RUNNER_LOCK", "STATES", "Refused", "alive", "cancel", "create", "folder", "interpreters", "jobs",
           "load", "log_tail", "period", "recordless", "root", "update", "view", "when"]

STATES = ("waiting", "running", "done", "failed", "missed", "cancelled")
ENDED = ("done", "failed", "missed", "cancelled")
ID = re.compile(r"s-\d{8}-[0-9a-f]{8}")
RUNNER_LOCK = "runner.lock"
"""Held by the one process that waits for and runs a job, so a job never has two and a dead one is seen to be gone."""
LOG_TAIL = 16_000
RUNS = 20
"""How many past runs of a job that repeats are kept in its record."""
EXTRA = "schedule.json"
FOLDER = "schedule"
"""The folder of a state root that holds the jobs."""
MISSED = "missed: "
PAST = "past"
_OWN = ("id", "name", "created", "at", "latest", "every", "state", "runs")


class Refused(ValueError):
    """A stored job that may not be read or run, with the reason."""


def root() -> Path:
    """Where the jobs are kept: under the state a person owns and an agent must not redirect (`poolhouse.home.guarded`)."""
    return home.guarded(FOLDER)


def folder(job: str) -> Path:
    """The folder of job ``job``; `Refused` for anything that is not a job's id."""
    if not ID.fullmatch(str(job)):
        raise Refused(f"{str(job)[:60]!r} is not the id of a job with a schedule")
    return root() / job


def _private(path: Path) -> None:
    if why := private_path.problem(path):
        raise Refused(f"{path} {why}; a job with a schedule is read only from files this account alone can write")


def _locked():
    top = root()
    top.mkdir(parents=True, exist_ok=True)
    private_dir(top)
    return only_one(top / ".lock", timeout=30.0, announce=lambda _line: None)


def _attempt(state: str, why: str) -> tuple[str, str]:
    """The outcome and reason of a run that ended as ``state``."""
    return {"done": ("done", why), "failed": ("failed", why), "missed": ("failed", MISSED + why), "cancelled": ("stopped", why)}[state]


def _ended(run: runner.Run) -> tuple[str, str]:
    """The state and the why of a run that ended."""
    if run.outcome == "stopped":
        return "cancelled", run.reason
    if run.outcome == "failed" and run.reason.startswith(MISSED):
        return "missed", run.reason[len(MISSED):]
    return run.outcome, run.reason


def _run(where: Path, number: int, ending: tuple[str, str], times: tuple[float, float], *, past: bool = False) -> None:
    """Write one attempt's run. A ``past`` run is one of a job that repeats that has ended and left the job waiting again: that one write is
    what says so, so there is no moment when the run has ended and the job is neither waiting nor ended."""
    started, ended = times
    state, why = ending
    outcome, reason = _attempt(state, why) if state != "running" else ("", "")
    (where / "runs").mkdir(exist_ok=True)
    private_dir(where / "runs")
    runner.write_run(runner.Run(job=where.name, number=number, started=runner.stamp(started), ended=runner.stamp(ended) if outcome else "",
                                outcome=outcome, reason=reason, phase=PAST if past else "", home=root()))
    private_file(where / "runs" / f"{number}.json")


def _in_hand(runs: list[runner.Run]) -> runner.Run | None:
    """The attempt the job is in: the newest run when it is open or ended the job, None when the job waits for its next time."""
    return runs[-1] if runs and (not runs[-1].outcome or runs[-1].phase != PAST) else None


def _write(where: Path, record: dict[str, Any]) -> None:
    """Keep ``record``. The runs go first, because they say where the job stands (cancelled, missed, ended, waiting again): a process
    killed between two writes leaves that decision made, and what the files after it hold (the times, then the job's other fields) is in
    its older form, never lost. A new job is written the other way: its job first and no run, and one with no ``schedule.json`` is
    refused when read."""
    ident, state = where.name, record["state"]
    schedule = f"at={float(record['at'])!r} latest={float(record['latest'])!r} every={float(record.get('every') or 0.0)!r}"
    steps = tuple((str(step.get("words") or ""),) for step in record.get("steps") or [] if isinstance(step, dict))
    job = runner.Job(kind="sequence", name=str(record.get("name") or ""), schedule=schedule, steps=steps, id=ident,
                     requester=str((record.get("by") or {}).get("who") or ""), created=runner.stamp(record.get("created") or 0.0), home=root())
    fresh = not (where / "job.json").exists()
    if fresh:
        runner.save(job)
    existing = runner.runs(job)
    held = _in_hand(existing)
    number = max((run.number for run in existing), default=0) + 1
    past: dict[str, Any] = {}
    adopted = False
    for entry in record.get("runs") or []:
        n = entry.get("n")
        if not isinstance(n, int):
            if state == "waiting" and held is not None and not adopted:   # the attempt in hand ended: it is the newest past run
                n, adopted = held.number, True
            else:
                n, number = number, number + 1
            entry["n"] = n
        _run(where, n, (entry["state"], str(entry.get("why") or "")), (entry.get("started") or entry.get("at") or 0.0, entry.get("ended") or 0.0),
             past=True)
        past[str(n)] = {key: value for key, value in entry.items() if key not in ("n", "state", "why")}
    if state != "waiting":
        current = held.number if held is not None and not adopted else number
        _run(where, current, (state, str(record.get("why") or "")), (record.get("started") or record.get("at") or 0.0, record.get("ended") or 0.0))
    if not fresh:
        runner.save(job)
    side = {key: value for key, value in record.items() if key not in _OWN}
    write_json(where / EXTRA, versioned({**side, "created": record.get("created") or 0.0, "name": record.get("name") or "", "past": past},
                                        runner.VERSION))
    for path in (where / "job.json", where / EXTRA):
        private_file(path)


def _read(job: str) -> dict[str, Any]:
    """The record of ``job`` from its job, its runs and what lies beside them."""
    where = folder(job)
    try:
        stored = runner.load(job, home=root())
    except FileNotFoundError:
        raise Refused(f"the record of {job} is not in the form a job with a schedule is kept in") from None
    found = read_json(where / "job.json", None)
    side = read_json(where / EXTRA, None)
    if not isinstance(side, dict) or not isinstance(found, dict) or found.get("version") != runner.VERSION or side.get("version") != runner.VERSION:
        raise Refused(f"the record of {job} is not in the form a job with a schedule is kept in")
    try:
        times = dict(word.split("=", 1) for word in stored.schedule.split())
        at, latest, every = float(times["at"]), float(times["latest"]), float(times["every"])
    except (KeyError, ValueError):
        raise Refused(f"the schedule of {job} is not in the form a job with a schedule is kept in") from None
    runs = runner.runs(stored)
    for run in runs:
        _private(where / "runs" / f"{run.number}.json")
    current = _in_hand(runs)
    past = side.get("past") if isinstance(side.get("past"), dict) else {}
    history = []
    for run in runs:
        if run is not current:
            state, why = _ended(run) if run.outcome else ("failed", run.reason)
            kept = {"at": runner.epoch(run.started), "started": runner.epoch(run.started), "ended": runner.epoch(run.ended), "results": {}}
            history.append({**kept, **(past.get(str(run.number)) or {}), "n": run.number, "state": state, "why": why})
    state = "waiting" if current is None else _ended(current)[0] if current.outcome else "running"
    record = {key: value for key, value in side.items() if key not in ("version", "past")}
    if current is not None and current.outcome:   # the run says how the job ended, whether or not the files after it were written
        record.update(why=_ended(current)[1], ended=record.get("ended") or runner.epoch(current.ended))
    return {**record, "id": job, "state": state, "at": at, "latest": latest, "every": every, "runs": history[-RUNS:]}


def create(record: dict[str, Any], prepare: Callable[[Path], None] | None = None) -> dict[str, Any]:
    """Keep a new job: ``prepare`` fills its folder (copies of its inputs, its record's own fields) before the record exists, so a
    job is never seen half made. Returns the record with its id."""
    job = f"s-{time.strftime('%Y%m%d')}-{secrets.token_hex(4)}"
    with _locked():
        where = folder(job)
        where.mkdir()
        private_dir(where)
    record.update(id=job, state="waiting", why="", checked=0.0, started=0.0, ended=0.0, results={}, cancel=None,
                  notice={"sent": 0.0, "error": ""}, runs=[], told="done")
    record.setdefault("runner", None)
    record.setdefault("every", 0.0)
    made = False
    try:
        (where / "work").mkdir(mode=0o700)
        if prepare is not None:
            prepare(where)
        made = True
    finally:
        if not made:
            shutil.rmtree(where, ignore_errors=True)
    with _locked():
        _write(where, record)
    return record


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


def load(job: str) -> dict[str, Any] | None:
    """The record of ``job``, None when there is none; `Refused` when it may not be trusted."""
    where = folder(job)
    if not (where / "job.json").exists() and not (where / "job.json").is_symlink():
        return None
    for path in (root(), where, where / "job.json"):
        _private(path)
    for path in (where / EXTRA,):
        _private(path)
    return _read(job)


def jobs() -> list[dict[str, Any]]:
    """Every job, oldest first. One that may not be trusted is listed as failed with the reason, and no process runs it."""
    top = root()
    out = []
    for where in sorted(top.iterdir()) if top.is_dir() else []:
        if not ID.fullmatch(where.name):
            continue
        try:
            record = load(where.name)
        except (Refused, OSError) as why:
            record = {"id": where.name, "state": "failed", "why": str(why), "refused": True, "at": 0.0, "latest": 0.0, "steps": [],
                      "results": {}, "name": "", "created": 0.0, "by": {}}
        if record is not None:
            out.append(record)
    return sorted(out, key=lambda one: (one.get("created") or 0, one["id"]))


def update(job: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """Read, ``change`` and write the record of ``job`` with nobody else writing between."""
    with _locked():
        record = load(job)
        if record is None:
            raise Refused(f"no job with a schedule {job}")
        change(record)
        _write(folder(job), record)
    return record


KEEP_ENDED = 30
"""How many ended jobs are kept, newest first, for `prune`."""


def delete(job: str) -> bool:
    """Remove the record, log and copies of ``job`` once it has ended and no process holds it; whether they were removed."""
    with _locked():
        found = load(job)
        if found is None or found["state"] not in ENDED or alive(job):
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
        if one.get("every"):
            newest[(one.get("name"), (one.get("by") or {}).get("cwd"))] = one["id"]
    ended = sorted((one for one in every if one["state"] in ENDED and not one.get("refused") and one["id"] not in newest.values()
                    and not alive(one["id"])),
                   key=lambda one: one.get("ended") or 0.0)
    owed = lambda one: not (one.get("notice") or {}).get("sent") and now - (one.get("ended") or 0.0) < unsent_days * 86400   # noqa: E731
    return [one["id"] for one in ended[: max(0, len(ended) - keep)] if not owed(one) and delete(one["id"])]


def alive(job: str) -> bool:
    """Whether a process holds the job, to wait for it or to run it."""
    return bool(held_by(folder(job) / RUNNER_LOCK))


def interpreters() -> list[str]:
    """The interpreters that jobs which have not ended name: each one's bench steps', and that of the process holding it. A
    runtime that holds one of them is not removed (`poolhouse.runtime_store.collect`)."""
    named = []
    for record in jobs():
        if record["state"] not in ENDED:
            named += [str((record.get(part) or {}).get("python") or "") for part in ("code", "runner")]
    return [one for one in named if one]


def cancel(job: str, by: str) -> dict[str, Any]:
    """Ask for ``job`` to be cancelled, audited. One that waits with no process ends at once; a process that holds it ends it, and
    stops the step it is running. A job that has ended is left as it ended."""
    def ask(record: dict[str, Any]) -> None:
        if record["state"] in ENDED:
            return
        record["cancel"] = {"by": by, "at": time.time()}
        if record["state"] == "waiting" and not alive(job):
            record.update(state="cancelled", why=f"cancelled by {by}", ended=time.time())

    record = update(job, ask)
    caller.record("schedule.cancel", job=job, by=by, state=record["state"])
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


def view(record: dict[str, Any]) -> dict[str, Any]:
    """What a person is shown of a job: its state, when it starts, why it waits and what each step came to."""
    state = record["state"]
    held = state not in ENDED and alive(record["id"])
    why = str(record.get("why") or "")
    if state not in ENDED and not held:
        why = (why + "; " if why else "") + ("no process holds this job now: it is picked up when Poolhouse is open or a "
                                             "`poolhouse schedule` command runs")
    results = record.get("results") or {}
    unrun = {"state": "not run" if state in ENDED else "queued", "seconds": 0, "why": ""}
    steps = [{"n": step["n"], "kind": step["kind"], "words": step["words"], **unrun, **results.get(str(step["n"]), {})}
             for step in record.get("steps") or []]
    by = record.get("by") or {}
    every, runs = record.get("every") or 0.0, record.get("runs") or []
    last = runs[-1] if runs else None
    last_run = f"{last['state']}, due {when(last['at'])}" + (f": {last['why']}" if last["why"] else "") if last else ""
    runner = (record.get("runner") or {}) if held else {}
    return {"id": record["id"], "name": record.get("name", ""), "state": state, "why": why, "held": held,
            "every": every, "repeats": period(every), "last_run": last_run, "runs": runs,
            "holder": {"pid": runner.get("pid"), "python": runner.get("python", "")} if runner else None,
            "at": record.get("at", 0.0), "latest": record.get("latest", 0.0), "starts": when(record.get("at", 0.0)),
            "latest_start": when(record.get("latest", 0.0)), "started": when(record.get("started", 0.0)),
            "ended": when(record.get("ended", 0.0)), "created": when(record.get("created", 0.0)),
            "by": str(by.get("agent") or by.get("who") or ""), "steps": steps, "cancel": bool(record.get("cancel")),
            "log": str(folder(record["id"]) / "log"), "notice": record.get("notice") or {}}
