"""One pause, sent to every machine in the pool, and what each of them said.

There is no pool-wide switch. `pause_fleet` asks each member the same thing
``poolhouse device pause`` asks one -- ``POST /availability`` -- so every machine still owns its
own answer. A machine that is off never receives the message; `seen` remembers the ones
this machine has met so `pause_table` can name it.

A machine that was off hears nothing, so it asks when it starts: `member_pause` reads the
pause off the pool's devices that answer and `adopt_pause` takes it.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse.home import expand

from .availability import Availability
from .remote import MemberError
from .roster import client_for, members

__all__ = [
    "ADOPT_S",
    "POOL_PAUSE",
    "SEEN_FILE",
    "SEEN_FOR_S",
    "UNHEARD",
    "Adopted",
    "Answer",
    "Fanout",
    "adopt_pause",
    "member_pause",
    "minutes_of",
    "pause_among",
    "pause_fleet",
    "pause_table",
    "remember_seen",
    "seen",
    "until",
]

SEEN_FILE = "fleet-seen.json"
"""Under the daemon's root: every machine this one has met."""
SEEN_FOR_S = 7 * 86400
UNHEARD = "did not answer; it will take work when it comes back"
REACH_S = 15.0
ADOPT_S = 2.5
"""How long a starting daemon listens for a pause before it takes work."""
POOL_PAUSE = "the pool was paused while this machine was away"
_SPAN = re.compile(r"(?:\s*\d+(?:\.\d+)?\s*(?:d|days?|h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)(?![a-z]))+\s*")


@dataclass(frozen=True, slots=True)
class Answer:
    """What one machine did when the whole fleet was paused or resumed."""

    name: str
    ok: bool
    said: str
    is_self: bool = False

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "said": self.said,
                "is_self": self.is_self}


@dataclass(frozen=True, slots=True)
class Fanout:
    """One availability change and where it is sent from."""

    root: Path | str
    resume: bool = False
    minutes: float | None = None
    reason: str = ""


def seen(root: Path | str) -> list[dict[str, Any]]:
    """Every machine met in the last week."""
    try:
        held = json.loads((expand(root) / SEEN_FILE).read_text())
    except (OSError, ValueError):
        return []
    fresh = time.time() - SEEN_FOR_S
    return [r for r in held if isinstance(r, dict) and r.get("name")
            and float(r.get("at") or 0.0) > fresh]


def remember_seen(rows: Sequence[dict[str, Any]], root: Path | str) -> Path:
    """Write down the machines that answered, keeping the ones met before."""
    now = time.time()
    kept = {str(r["name"]): {"name": str(r["name"]),
                             "base_url": str(r.get("base_url") or ""), "at": now}
            for r in rows}
    for old in seen(root):
        kept.setdefault(str(old["name"]), old)
    path = expand(root) / SEEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(kept.values(), key=lambda r: r["name"]), indent=1))
    return path


def minutes_of(span: str) -> float | None:
    """``'2h 30m'`` or ``'1d'`` as minutes; None when it is not a length of time, a number with no unit included."""
    from poolhouse.units import parse_duration

    seconds = parse_duration(span) if _SPAN.fullmatch(span) else None
    return seconds / 60 if seconds else None


def until(said: dict[str, Any]) -> str:
    """What one machine's availability reply means, in a few words."""
    if not said.get("paused"):
        return "taking work again" if said.get("available", True) else f"still not taking work: {said.get('unavailable_because')}"
    when = said.get("paused_until")
    if not when:
        return "paused until it is resumed"
    stamp = time.localtime(float(when))
    shape = "%H:%M" if stamp.tm_yday == time.localtime().tm_yday else "%a %H:%M"
    return "paused until " + time.strftime(shape, stamp)


def pause_fleet(what: Fanout, rows: Sequence[dict[str, Any]]) -> list[Answer]:
    """Send one pause or resume to each machine, and what each said."""
    remember_seen(rows, what.root)
    action = "resume" if what.resume else "pause"
    fields: dict[str, Any] = {}
    if not what.resume:
        fields = {k: v for k, v in (("minutes", what.minutes), ("reason", what.reason))
                  if v}
    out: list[Answer] = []
    for row in rows:
        name, mine = str(row["name"]), bool(row.get("is_self"))
        member = client_for(row, root=what.root, timeout=REACH_S)
        if member is None:
            out.append(Answer(name, False, "this device holds no credential for this machine", mine))
            continue
        try:
            out.append(Answer(name, True, until(member.availability(action, **fields)),
                              mine))
        except (MemberError, OSError, ValueError) as exc:
            told = str(exc)
            out.append(Answer(name, False,
                              UNHEARD if "unreachable" in told else told[-160:], mine))
    answered = {a.name for a in out}
    out.extend(Answer(str(old["name"]), False, UNHEARD)
               for old in seen(what.root) if str(old["name"]) not in answered)
    return out


def pause_table(answers: Sequence[Answer], *, resume: bool = False,
                span: str = "") -> str:
    """What the machines did, as text, naming every one that did not hear it."""
    reached = [a for a in answers if a.ok]
    missed = [a for a in answers if not a.ok]
    cells = {a.name: a.name + (" (this machine)" if a.is_self else "") for a in answers}
    wide = max((len(c) for c in cells.values()), default=4)
    lines = [f"resumed {len(reached)} of {len(answers)} machines" if resume
             else (f"paused {len(reached)} of {len(answers)} machines "
                   + (f"for {span}" if span else "until they are resumed"))]
    lines += [f"  {cells[a.name]:<{wide}}  {a.said}" for a in answers]
    if missed:
        which = "machine" if len(missed) == 1 else "machines"
        lines += ["",
                  f"{len(missed)} {which} did not hear this. A machine that is off or "
                  "asleep takes work",
                  "as soon as it is running again; run this command once it is back."]
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class Adopted:
    """A pause one machine takes from another, and who it came from."""

    name: str
    until: float
    reason: str

    def said(self) -> str:
        """The pause in a few words, for the line a starting daemon prints."""
        if self.until == math.inf:
            when = "until it is resumed"
        else:
            when = "until " + time.strftime("%a %H:%M", time.localtime(self.until))
        return f"{self.reason}, {when} (from {self.name})"


def _reported(row: dict[str, Any]) -> dict[str, Any]:
    """The availability half of a member row, whether it is loose or under ``device``."""
    said = row.get("availability") or (row.get("device") or {}).get("availability")
    return said if isinstance(said, dict) else {}


def pause_among(rows: Sequence[dict[str, Any]], *,
                now: float | None = None) -> Adopted | None:
    """The pause that lasts longest among these members, or None when none is in force."""
    now = time.time() if now is None else now
    best: Adopted | None = None
    for row in rows:
        said = _reported(row)
        # `Availability.public` reports paused_until as null both for no pause and for
        # one with no end, so the boolean is the only thing that says which.
        if not said.get("paused"):
            continue
        held = said.get("paused_until")
        until = math.inf if held is None else float(held)
        if until <= now:
            continue
        if best is None or until > best.until:
            best = Adopted(str(row.get("name") or "a member"), until,
                           str(said.get("paused_reason") or ""))
    return best


def member_pause(*, timeout_s: float = ADOPT_S, port: int | None = None) -> Adopted | None:
    """Ask the pool's devices that answer and return the pause they are under."""
    try:
        rows = members(timeout_s=timeout_s) if port is None else members(timeout_s=timeout_s, port=port)
    except PermissionError:
        return None
    return pause_among(rows)


def adopt_pause(schedule: Availability, found: Adopted | None) -> Adopted | None:
    """Take ``found`` unless this machine is already paused for at least as long."""
    if found is None:
        return None
    if schedule.paused and (schedule.paused_until or math.inf) >= found.until:
        return None
    schedule.paused_until = found.until
    schedule.paused_reason = found.reason or POOL_PAUSE
    schedule.paused_by = ""   # the pool's pause, not the one a member made here
    return found
