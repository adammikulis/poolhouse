"""What the card runner keeps under the state root: for each project, the hold, its release and what became of each card's runs; the last
listing, which the web page shows; and, for the computer, when someone else was last seen with the model.

A card's file says what the work is (`poolhouse.cards`); this says where a run of it stands. Nothing here is a second backlog: only cards the
project holds are listed, and what is kept of accepted work is dropped once its card has landed.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Any

from poolhouse import files, home, lock

__all__ = ["VERSION", "edit", "folder", "graded", "hold", "known", "landed", "landing", "last_seen", "number", "publish", "published", "ran", "read",
           "saw_others", "since", "unwatch", "watching"]

VERSION = 1


def folder() -> Path:
    path = home.state("cards")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _file(project: Path) -> Path:
    return folder() / f"{hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:16]}.json"


def read(project: Path) -> dict[str, Any]:
    """The ledger of ``project``: ``hold`` (a lead's reason, or empty) and when it began (``held_at``), ``release``, ``cards`` (each card's entry
    by id), ``ran`` (the latest run to end with an outcome: ``at``, ``card``, ``state``) and ``watch`` (what `since` keeps)."""
    found = files.read_json(_file(project), {})
    found = found if isinstance(found, dict) and found.get("version") == VERSION else {}
    cards = found.get("cards")
    return {"version": VERSION, "project": str(project.resolve()), "hold": str(found.get("hold") or ""),
            "held_at": number(found.get("held_at")),
            "release": found.get("release") if isinstance(found.get("release"), dict) else {},
            "cards": cards if isinstance(cards, dict) else {},
            "ran": found.get("ran") if isinstance(found.get("ran"), dict) else {},
            "watch": found.get("watch") if isinstance(found.get("watch"), dict) else {}}


def number(value: object) -> float:
    """``value`` as a time or a count when it is a number, else 0: a record a person or an older Poolhouse wrote by hand is read as absent."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def known() -> list[Path]:
    """The projects this computer has a ledger for, whose folders exist."""
    found = (files.read_json(path, {}) for path in sorted(folder().glob("*.json")))
    return [Path(str(each["project"])) for each in found if isinstance(each, dict) and each.get("version") == VERSION and each.get("project")
            and Path(str(each["project"])).is_dir()]


def hold(project: Path, why: str, at: float) -> None:
    """Hold the runner of ``project`` since ``at``, for ``why``."""
    edit(project, lambda ledger: ledger.update(hold=why, held_at=at))


def ran(project: Path, card: str, state: str, at: float) -> None:
    """Keep that a run on ``card`` ended with an outcome (``state``: `review` or `returned`) at ``at``: the one record of whether the device's
    model is at work, which outlives the card (a landed card's entry is dropped)."""
    edit(project, lambda ledger: ledger.update(ran={"at": at, "card": card, "state": state}))


def since(project: Path, kind: str, now: float) -> float:
    """When ``kind`` (a name for a standing the daily check of local compute looks at) was first seen to hold without a break: ``now`` the
    first time, and while the same kind is asked for again; a different kind, or a record without a time, starts again. A break is `unwatch`."""
    def change(ledger: dict[str, Any]) -> float:
        at = number(ledger["watch"].get("at"))
        if ledger["watch"].get("kind") != kind or not at:
            ledger["watch"] = {"kind": kind, "at": now}
            return now
        return at

    return edit(project, change)


def unwatch(project: Path) -> None:
    """End what `since` keeps: the standing it watched no longer holds, so the next time it holds is a new one."""
    if read(project)["watch"]:
        edit(project, lambda ledger: ledger.update(watch={}))


def watching(project: Path) -> Path:
    """The lock held while the running card of ``project`` is looked at, so one caller at a time settles or stops it."""
    return _file(project).with_suffix(".watch.lock")


@contextlib.contextmanager
def _held(project: Path) -> Iterator[None]:
    with lock.held(_file(project).with_suffix(".lock")):
        yield


def edit(project: Path, change: Callable[[dict[str, Any]], Any]) -> Any:
    """What ``change`` returns after it edited the ledger of ``project`` under its lock, which is then written."""
    with _held(project):
        found = read(project)
        result = change(found)
        files.write_json(_file(project), found)
        _file(project).chmod(0o600)
        return result


def landing(entry: dict[str, Any]) -> dict[str, Any]:
    """The landing of the work ``entry`` holds now: the one recorded for the agent and commit it has accepted. Empty for none, and for one of
    work the card no longer holds, which nothing merges."""
    found = entry.get("landing")
    if entry.get("state") != "accepted" or not isinstance(found, dict):
        return {}
    return found if (found.get("delegate"), found.get("commit")) == (entry.get("delegate"), entry.get("commit")) else {}


def _rejected(card: str, entry: dict[str, Any], grade: dict[str, Any]) -> str:
    """Reject the work of ``entry`` by ``grade``: ready again, its proposed landing withdrawn. Work that has merged stays accepted."""
    proposed = landing(entry)
    if proposed.get("state") == "merged":
        return f"card {card} has merged as pull request {proposed.get('pr')}: this grade is recorded and withdraws nothing"
    entry.update(state="", why="", landing={}, accepted_by="", reasons=[*entry.get("reasons", []), f"{grade['verdict']}: {grade['critique']}"[:2000]])
    left = f"; nothing here merges pull request {proposed['pr']} now: close it" if proposed else ""
    return f"card {card} rejected: it is ready again, and its next run is told why{left}"


def graded(project: Path, card: str, name: str, grade: dict[str, Any], gone: Collection[str] = ()) -> str:
    """What a lead's ``grade`` of agent ``name`` does to ``card``, as a sentence; empty when it changes nothing. A checked `correct` accepts work
    that waits for review, and the accept stays that lead's, which lands it, until it is one of ``gone`` (the sessions that have ended). Work that
    was sent back is accepted by no grade. A lower verdict rejects the work, accepted work and its proposed landing too, and the next run is given
    the reasons."""
    def change(ledger: dict[str, Any]) -> str:
        entry = ledger["cards"].get(card)
        if not entry or entry.get("delegate") != name or entry.get("state") not in ("review", "returned", "accepted"):
            return ""
        if grade["verdict"] != "correct":
            return _rejected(card, entry, grade)
        if entry["state"] == "returned":
            return f"card {card} was sent back, which no grade accepts: split it, correct it, or `poolhouse-agent cards retry {card}`"
        grader, first = str(grade.get("grader") or ""), str(entry.get("accepted_by") or "")
        if entry["state"] == "accepted" and first and first not in gone:
            return "" if first == grader else f"card {card} is accepted by {first}, which lands it"
        if not grade.get("verified"):
            return f"card {card} is accepted by a grade with a check (--check)"
        entry.update(state="accepted", why="", accepted_by=grader)
        return f"card {card} accepted: open or update the pull request of {entry.get('branch')} and merge it; landing deletes the card"

    return edit(project, change)


def landed(project: Path, present: Collection[str]) -> None:
    """Drop what is kept of accepted work whose card is not in ``present``: its change has landed, and a later card of that name starts fresh."""
    def change(ledger: dict[str, Any]) -> None:
        for ident in [ident for ident, entry in ledger["cards"].items() if entry.get("state") == "accepted" and ident not in present]:
            del ledger["cards"][ident]

    edit(project, change)


def saw_others(at: float) -> None:
    """Keep that someone else had the model or the device at ``at``, on a clock every process shares: whoever looked (the runner, `cards wait` or a
    grade), the runner that starts the next card reads it, one started since too."""
    files.write_json(folder() / "seen.json", files.versioned({"at": at}, VERSION))


def last_seen() -> float | None:
    """When `saw_others` was last told of someone, by any process of this computer; None for never."""
    found = files.read_json(folder() / "seen.json", {})
    at = found.get("at") if isinstance(found, dict) and found.get("version") == VERSION else None
    return float(at) if isinstance(at, (int, float)) else None


def publish(listing: dict[str, Any]) -> None:
    """Keep ``listing``, the cards of one project as they stand now, for the web page."""
    path = folder() / "view.json"
    files.write_json(path, files.versioned(listing, VERSION))
    path.chmod(0o600)


def published() -> dict[str, Any]:
    """The last listing `publish` kept, or ``{}`` when there is none."""
    found = files.read_json(home.state("cards", "view.json"), {})
    return found if isinstance(found, dict) and found.get("version") == VERSION else {}
