"""Spread a list of jobs over the members that can run them."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from poolhouse.log import emitting

from .calibration import BENCH_KIND
from .pool import Requires, Score, candidates, eligible
from .rates import Rates
from .remote import Member

__all__ = ["Placement", "Unit", "run"]

QUARANTINE_AFTER = 3
"""Consecutive failures before a member is set aside. Three, not one: a member that fails"""


@dataclass(frozen=True, slots=True)
class Unit:
    """One piece of work, and what it needs from whatever runs it."""

    id: str
    argv: Sequence[str]
    name: str = ""
    requires: Requires = Requires()
    member: str = ""
    """Pin to one member, by name or machine id. Empty means place it automatically."""
    work: float = 1.0
    """How much work this is, in whatever unit ``kind``'s measured rate is in."""


@dataclass
class Placement:
    """Where a unit ended up, and how it went."""

    unit_id: str
    state: str = "pending"
    """pending | done | failed | stopped | unreachable | unplaceable"""
    member: str = ""
    machine: str = ""
    base_url: str = ""
    job_id: str = ""
    returncode: int | None = None
    attempts: int = 0
    tried: tuple[str, ...] = ()
    started_at: float = 0.0
    finished_at: float = 0.0
    error: str = ""

    @property
    def elapsed_s(self) -> float:
        return max(0.0, (self.finished_at or time.time()) - self.started_at)

    @property
    def ok(self) -> bool:
        return self.state == "done"


class _Fanout:
    """The shared state and logic for running units across members."""

    def __init__(self, units: Sequence[Unit], *, kind: str = "", retries: int = 1,
                 poll_s: float = 2.0, rates: Rates,
                 held: Callable[[Member, Unit], float] | None = None,
                 on_event: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self.units = units
        self.kind = kind
        self.retries = retries
        self.poll_s = poll_s
        self.rates = rates
        self.held = held
        self.emit = emitting(on_event)

        self.results: dict[str, Placement] = {u.id: Placement(unit_id=u.id) for u in units}
        self.by_id = {u.id: u for u in units}
        self.pending = [u.id for u in units]
        self.strikes: dict[str, int] = {}
        self.cooldown: dict[str, float] = {}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.live: dict[str, tuple[Member, str]] = {}
        self.admits: dict[str, tuple[str, ...]] = {}

    def take(self, machine: str) -> str | None:
        """The next unit the member on ``machine`` may run, or None."""
        with self.lock:
            for uid in list(self.pending):
                if machine not in self.admits.get(uid, ()):
                    continue
                if (machine in self.results[uid].tried and len(self.results[uid].tried) <= self.retries
                        and any(o != machine for o in self._admitting(uid))):
                    continue
                self.pending.remove(uid)
                return uid
            return None

    def _admitting(self, uid: str) -> list[str]:
        return list(self.admits.get(uid, ()))

    def _place_unit(self, uid: str, member: Member, machine: str, name: str) -> Placement:
        """Submit one unit to a member and wait for it to finish."""
        unit = self.by_id[uid]
        place = self.results[uid]
        place.attempts += 1
        place.tried = tuple(dict.fromkeys((*place.tried, machine)))
        place.member, place.machine, place.base_url = name, machine, member.base_url
        place.started_at = place.started_at or time.time()
        self.emit("start", unit=uid, member=name, attempt=place.attempts)
        try:
            job = member.submit(list(unit.argv), name=unit.name or uid)
            place.job_id = job["id"]
            with self.lock:
                self.live[uid] = (member, job["id"])
            final = member.wait(job["id"], poll_s=self.poll_s)
            place.returncode = final.get("returncode")
            place.state = "done" if final.get("state") == "done" else "failed"
            place.error = "" if place.ok else f"exit {place.returncode}"
        except Exception as exc:                  # noqa: BLE001
            place.state = "unreachable"
            place.error = str(exc)
        finally:
            with self.lock:
                self.live.pop(uid, None)
        place.finished_at = time.time()
        return place

    def _handle_result(self, uid: str, place: Placement, member: Member,
                       machine: str, name: str) -> None:
        """Count a success or failure, and quarantine or requeue as needed."""
        unit = self.by_id[uid]

        if place.ok:
            self.strikes[machine] = 0
            rate = self.rates.record(machine, self.kind, units=unit.work,
                                     seconds=place.elapsed_s)
            self.emit("done", unit=uid, member=name, seconds=place.elapsed_s, rate=rate)
            return

        self.strikes[machine] = self.strikes.get(machine, 0) + 1
        self.emit("fail", unit=uid, member=name, state=place.state, error=place.error)
        if self.strikes[machine] >= QUARANTINE_AFTER:
            wait = min(300.0, 30.0 * 2 ** (self.strikes[machine] - QUARANTINE_AFTER))
            self.cooldown[machine] = time.time() + wait
            self.emit("quarantine", member=name, seconds=wait, strikes=self.strikes[machine])

        if len(place.tried) <= self.retries and len(self._admitting(uid)) > len(place.tried):
            place.state = "pending"
            with self.lock:
                self.pending.append(uid)
        elif place.state == "pending":
            place.state = "failed"

    def worker(self, member: Member, machine: str, name: str) -> None:
        """Run units until stopped or out of work."""
        while not self.stop.is_set():
            held_until = self.cooldown.get(machine, 0.0)
            if held_until > time.time():
                if all(self.results[u].state != "pending" for u in self.by_id):
                    return
                time.sleep(min(1.0, held_until - time.time()))
                continue
            uid = self.take(machine)
            if uid is None:
                if all(self.results[u].state != "pending" for u in self.by_id):
                    return
                time.sleep(0.1)
                continue
            place = self._place_unit(uid, member, machine, name)
            self._handle_result(uid, place, member, machine, name)

    def place_units(self, snapshot: list) -> None:
        """Decide which members can run each unit, and mark unplaceable ones."""
        for unit in self.units:
            kept, refused = eligible(list(snapshot), unit.requires)
            if unit.member:
                kept = [c for c in kept if unit.member in (c.name, c.machine)]
            self.admits[unit.id] = tuple(c.machine for c in kept)
            if not kept:
                place = self.results[unit.id]
                place.state = "unplaceable"
                place.error = "; ".join(f"{n}: {r}" for n, r in sorted(refused.items())) \
                    or "no member answered"
                place.finished_at = time.time()
                with self.lock:
                    if unit.id in self.pending:
                        self.pending.remove(unit.id)
                self.emit("unplaceable", unit=unit.id, reasons=refused)

    def run_and_join(self, snapshot: list) -> None:
        """Start the worker threads and wait for them; stop live jobs on interrupt."""
        threads = [threading.Thread(target=self.worker, args=(c.member, c.machine, c.name),
                                    daemon=True, name=f"fanout-{c.name}-{i}")
                   for c in snapshot for i in range(max(1, c.slots))]
        for t in threads:
            t.start()
        try:
            for t in threads:
                t.join()
        except BaseException:
            self.stop.set()
            with self.lock:
                outstanding = list(self.live.items())
            for uid, (member, job_id) in outstanding:
                try:
                    member.stop(job_id)
                    self.results[uid].state = "stopped"
                except Exception:                         # noqa: BLE001
                    pass
            raise
        finally:
            self.stop.set()
            with contextlib.suppress(OSError):
                self.rates.save()

    def mark_unrun(self) -> None:
        """Any unit still pending at the end never ran; mark it failed."""
        for place in self.results.values():
            if place.state == "pending":
                place.state = "failed"
                place.error = place.error or "never ran"


def run(units: Sequence[Unit], members: Sequence[Member], *, kind: str = "",
        score: Score | None = None, retries: int = 1, poll_s: float = 2.0,
        rates: Rates | None = None,
        held: Callable[[Member, Unit], float] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        ) -> list[Placement]:
    """Run every unit on some member, and report where each one went."""
    if not members:
        raise ValueError("no members to run on")

    rates = rates if rates is not None else Rates()
    fanout = _Fanout(units, kind=kind, retries=retries, poll_s=poll_s,
                     rates=rates, held=held, on_event=on_event)

    bench = {machine: score for (machine, k), score in rates.as_map().items()
             if k == BENCH_KIND}
    snapshot = candidates(members, kind=kind, rates=rates.as_map(), bench=bench)

    fanout.place_units(snapshot)
    fanout.run_and_join(snapshot)
    fanout.mark_unrun()

    return [fanout.results[u.id] for u in units]
