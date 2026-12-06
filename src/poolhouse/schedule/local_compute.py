"""The daily check `local-compute-used`: the owner's standing order that his local compute works on the repository's code constantly
(docs/agent-policy.md, section 6), read from what the card runner keeps (`poolhouse.cards_ledger`) and not from its log.

It is `ok` when a job ended with an outcome in the last 24 hours or no job was due, and `failed`, with why, when the model had work and did
not do it: cards ready and none run, the runner held for more than a day, or no card written for more than a day. A failure is also told to
each live lead of the project's board, once a day while it stands (`poolhouse.cards_keep.Teller`, the runner's way of telling what waits for a lead). It is `skipped`, with
why, where the check cannot be made: no project with a card queue is known here, or the card model is not installed.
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
    cards,
    cards_keep,
    cards_ledger,
    cards_run,
    jobs,
    paths,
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
    """The projects whose card queue this device keeps: each one with a ledger, and the source checkout this runs from if it holds cards."""
    found = cards_ledger.known()
    source = paths.source_checkout()
    if source is not None and (source / cards.FOLDER).is_dir() and source.resolve() not in {each.resolve() for each in found}:
        found.append(source)
    return found


def _installed(models: Callable[[], list[Any]] | None) -> bool:
    """Whether a model of the cards' kind is installed here (`cards_run.CARD_MODEL`)."""
    return any(model_matches(str(each.path), cards_run.CARD_MODEL) for each in (models or discover.discover)())


def _held_since(root: Path, ledger: dict[str, Any], reason: str, now: float) -> float:
    """When the runner of ``root`` was first held for ``reason``: the earliest of when a lead's hold or the project's hold file was written
    and when this check first saw it."""
    seen = cards_ledger.since(root, f"held {hashlib.sha256(reason.encode()).hexdigest()[:16]}", now)
    written = float(ledger["held_at"]) if ledger["hold"] else 0.0
    if not ledger["hold"] and cards.stated(root) and (root / cards.HOLD).is_file():
        written = (root / cards.HOLD).stat().st_mtime
    return min(seen, written) if written else seen


def _look(root: Path, now: float, runner: Callable[[], bool], models: Callable[[], list[Any]] | None) -> Result:
    """What one project's queue comes to. A standing that is timed (an empty queue, a hold) is timed from when it began without a break: a look
    that finds neither ends what was kept, so one that comes again later is timed afresh."""
    watching: list[str] = []
    answer = _decide(root, now, runner, models, watching)
    if not watching:
        cards_ledger.unwatch(root)
    return answer


def _decide(root: Path, now: float, runner: Callable[[], bool], models: Callable[[], list[Any]] | None, watching: list[str]) -> Result:
    ledger = cards_ledger.read(root)
    standing = cards_run.standing(root)
    states = Counter(each.state for each in standing)
    last = cards_ledger.number(ledger["ran"].get("at"))
    ran = f"the last job ended {record.when(last)}" if last else "no job has ended here yet"
    if now - last < DAY_S:
        return "ok", f"a job ended in the last 24 h: card {ledger['ran'].get('card')} came to {ledger['ran'].get('state')} ({ran})"
    if not standing:
        watching.append("empty")
        since = cards_ledger.since(root, "empty", now)
        if now - since >= DAY_S:
            return "failed", f"no jobs written: stock the queue. No card has been in {root / cards.FOLDER} for {_ago(now, since)}, and {ran}"
        return "ok", f"the queue is empty since {record.when(since)}; a lead stocks it within a day ({ran})"
    if states["running"]:
        running = next(each.card.id for each in standing if each.state == "running")
        return "ok", f"card {running} is running ({ran})"
    if reason := cards.held(root, ledger):
        watching.append("held")
        since = _held_since(root, ledger, reason, now)
        said = f"the runner has been held for {_ago(now, since)} (since {record.when(since)}): {reason}; {ran}"
        return ("failed", said) if now - since >= DAY_S else ("ok", said)
    if ready := [each.card.id for each in standing if each.state == "ready"]:
        if not _installed(models):
            return "skipped", f"{len(ready)} card(s) are ready, but the card model {cards_run.CARD_MODEL} is not installed here"
        working = "the runner is running" if runner() else "the runner is not running"
        return "failed", f"{len(ready)} card(s) ready ({', '.join(ready[:4])}) and no job ended in 24 h; {working}; {ran}"
    left = ", ".join(f"{count} {state}" for state, count in sorted(states.items()))
    return "ok", f"no card is ready ({left}), so no job was due; {ran}"


def _told_one(root: Path, why: str) -> None:
    news = {hashlib.sha256(why.encode()).hexdigest()[:16]:
            f"the daily check {NAME} failed: {why}. The owner's standing order is that local compute works on this repository constantly "
            "(docs/agent-policy.md, section 6): release the queue, stock it or end the hold, and report the model's state."}
    held: dict[str, Any] = {}
    release = cards_ledger.read(root)["release"]
    cards_keep.Teller(lambda: cards_keep.runner_session(release, root, held)).tell(news)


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
        return "skipped", "no project with a card queue is known on this device, so there is nothing for local compute to work on"
    alive = runner or (lambda: bool(jobs.alive("runner", home=cards_ledger.folder())))
    answers = {each: _look(each, now(), alive, models) for each in found}
    failures = {each: why for each, (state, why) in answers.items() if state == "failed"}
    if failures:
        tell(failures)
    order = {"failed": 0, "ok": 1, "skipped": 2}
    state = min((state for state, _why in answers.values()), key=order.__getitem__)
    said = "; ".join(f"{each.name}: {why}" if len(answers) > 1 else why for each, (_state, why) in answers.items() if _state == state)
    return state, said
