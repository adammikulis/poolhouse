"""The daily check `local-compute-used`: the owner's standing order that his local compute works on the repository's code constantly
(docs/agent-policy.md, section 6), read from what the backlog runner keeps (`poolhouse.backlog_ledger`) and not from its log.

It is `ok` when a job ended with an outcome in the last 24 hours or no job was due, and `failed`, with why, when the model had work and did
not do it: jobs ready and none run, the runner held for more than a day, or no job written for more than a day. A failure is also told to
each live lead of the project's board, once a day while it stands (`poolhouse.backlog_keep.Teller`, the runner's way of telling what waits for a lead). It is `skipped`, with
why, where the check cannot be made: no project with a job queue is known here, or the job model is not installed.
"""

from __future__ import annotations

import contextlib
import hashlib
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import (
    backlog,
    backlog_keep,
    backlog_ledger,
    backlog_run,
    paths,
    runtime_store,
    schedule_record as record,
)
from poolhouse.hub import discover
from poolhouse.serve.matching import model_matches

__all__ = ["DAY_S", "NAME", "used"]

NAME = "local-compute-used"
DAY_S = 24 * 3600.0
Result = tuple[str, str]
"""``ok``, ``failed`` or ``skipped``, and why: what every daily check answers."""


def _ago(now: float, then: float) -> str:
    return f"{(now - then) / 3600:.0f} h"


def _projects() -> list[Path]:
    """The projects whose job queue this device keeps: each one with a ledger, the source checkout this runs from, and the one the
    installed runtime was built from (an installed job runs from no checkout), each if it holds jobs."""
    found = backlog_ledger.known()
    built = runtime_store.read_state().get("checkout")
    for source in (paths.source_checkout(), Path(built) if built else None):
        if source is not None and (source / backlog.FOLDER).is_dir() and source.resolve() not in {each.resolve() for each in found}:
            found.append(source)
    return found


def _installed(models: Callable[[], list[Any]] | None) -> bool:
    """Whether a model of the jobs' kind is installed here (`backlog_keep.JOB_MODEL`)."""
    return any(model_matches(str(each.path), backlog_keep.JOB_MODEL) for each in (models or discover.discover)())


def _held_since(root: Path, ledger: dict[str, Any], reason: str, now: float) -> float:
    """When the runner of ``root`` was first held for ``reason``: the earliest of when a lead's hold or the project's hold file was written
    and when this check first saw it."""
    seen = backlog_ledger.since(root, f"held {hashlib.sha256(reason.encode()).hexdigest()[:16]}", now)
    written = float(ledger["held_at"]) if ledger["hold"] else 0.0
    if not ledger["hold"] and backlog.stated(root) and (root / backlog.HOLD).is_file():
        written = (root / backlog.HOLD).stat().st_mtime
    return min(seen, written) if written else seen


def _look(root: Path, now: float, runner: Callable[[], bool], models: Callable[[], list[Any]] | None) -> Result:
    """What one project's queue comes to. A standing that is timed (an empty queue, a hold) is timed from when it began without a break: a look
    that finds neither ends what was kept, so one that comes again later is timed afresh."""
    watching: list[str] = []
    answer = _decide(root, now, runner, models, watching)
    if not watching:
        backlog_ledger.unwatch(root)
    return answer


def _decide(root: Path, now: float, runner: Callable[[], bool], models: Callable[[], list[Any]] | None, watching: list[str]) -> Result:
    ledger = backlog_ledger.read(root)
    standing = backlog_run.standing(root)
    states = Counter(each.state for each in standing)
    latest = backlog_ledger.ran(root)
    last = latest.get("at", 0.0)
    ran = f"the last job ended {record.when(last)}" if last else "no job has ended here yet"
    if now - last < DAY_S:
        return "ok", f"a job ended in the last 24 h: job {latest['spec']} came to {latest['state']} ({ran})"
    if not standing:
        watching.append("empty")
        since = backlog_ledger.since(root, "empty", now)
        if now - since >= DAY_S:
            return "failed", f"no jobs written: stock the queue. No job has been in {root / backlog.FOLDER} for {_ago(now, since)}, and {ran}"
        return "ok", f"the queue is empty since {record.when(since)}; a lead stocks it within a day ({ran})"
    if states["running"]:
        running = next(each.spec.id for each in standing if each.state == "running")
        return "ok", f"job {running} is running ({ran})"
    if reason := backlog.held(root, ledger):
        watching.append("held")
        since = _held_since(root, ledger, reason, now)
        said = f"the runner has been held for {_ago(now, since)} (since {record.when(since)}): {reason}; {ran}"
        return ("failed", said) if now - since >= DAY_S else ("ok", said)
    if ready := [each.spec.id for each in standing if each.state == "ready"]:
        if not _installed(models):
            return "skipped", f"{len(ready)} job(s) are ready, but the job model {backlog_keep.JOB_MODEL} is not installed here"
        working = "the runner is running" if runner() else "the runner is not running"
        return "failed", f"{len(ready)} job(s) ready ({', '.join(ready[:4])}) and no job ended in 24 h; {working}; {ran}"
    left = ", ".join(f"{count} {state}" for state, count in sorted(states.items()))
    return "ok", f"no job is ready ({left}), so no job was due; {ran}"


def _told_one(root: Path, why: str) -> None:
    news = {hashlib.sha256(why.encode()).hexdigest()[:16]:
            f"the daily check {NAME} failed: {why}. The owner's standing order is that local compute works on this repository constantly "
            "(docs/agent-policy.md, section 6): release the queue, stock it or end the hold, and report the model's state."}
    held: dict[str, Any] = {}
    release = backlog_ledger.read(root)["release"]
    backlog_keep.Teller(lambda: backlog_keep.runner_session(release, root, held)).tell(news)


def _told(failures: dict[Path, str]) -> None:
    """Tell each live lead of each failing project's board what the check found, once a day while it stands: the runner's own channel."""
    for root, why in failures.items():
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            _told_one(root, why)


def used(*, projects: Callable[[], list[Path]] | None = None, now: Callable[[], float] = time.time,
         runner: Callable[[], bool] | None = None, models: Callable[[], list[Any]] | None = None, tell: Callable[[dict[Path, str]], None] = _told) -> Result:
    """Whether the device's local compute works on the project's code: see the module. Several projects answer as the worst of them."""
    found = (projects or _projects)()
    if not found:
        return "skipped", "no project with a job queue is known on this device, so there is nothing for local compute to work on"
    alive = runner or (backlog_ledger.runner_running)
    answers = {each: _look(each, now(), alive, models) for each in found}
    failures = {each: why for each, (state, why) in answers.items() if state == "failed"}
    if failures:
        tell(failures)
    order = {"failed": 0, "ok": 1, "skipped": 2}
    state = min((state for state, _why in answers.values()), key=order.__getitem__)
    said = "; ".join(f"{each.name}: {why}" if len(answers) > 1 else why for each, (_state, why) in answers.items() if _state == state)
    return state, said
