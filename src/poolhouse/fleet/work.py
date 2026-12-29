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
    """The state shared across worker threads and the scheduling logic around it."""

    def __init__(self, units: Sequence[Unit], kind: str, retries: int,
                 poll_s: float, rates: Rates,
                 on_event: Callable[[str, dict[str, Any]], None] | None) -> None:
        self._units = units
        self._by_id = {u.id: u for u in units}
        self._results = {u.id: Placement(unit_id=u.id) for u in units}
        self._pending = [u.id for u in units]
        self._strikes: dict[str, int] = {}
        self._cooldown: dict[str, float] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._live: dict[str, tuple[Member, str]] = {}
        self._admits: dict[str, tuple[str, ...]] = {}
        self._kind = kind
        self._retries = retries
        self._poll_s = poll_s
        self._rates = rates
        self.emit = emitting(on_event)

    def take(self, machine: str) -> str | None:
        """The next unit the member on ``machine`` may run, or None."""
        with self._lock:
            for uid in list(self._pending):
                if machine not in self._admits.get(uid, ()):
                    continue
                if (machine in self._results[uid].tried
                        and len(self._results[uid].tried) <= self._retries
                        and any(o != machine for o in self._admitting(uid))):
                    continue
                self._pending.remove(uid)
                return uid
            return None

    def _admitting(self, uid: str) -> list[str]:
        return list(self._admits.get(uid, ()))

    def _all_done(self) -> bool:
        return all(p.state != "pending" for p in self._results.values())

    def _run_one(self, member: Member, machine: str, name: str, uid: str) -> None:
        """Submit and wait for one unit on one member, updating its Placement."""
        unit = self._by_id[uid]
        place = self._results[uid]
        place.attempts += 1
        place.tried = tuple(dict.fromkeys((*place.tried, machine)))
        place.member, place.machine, place.base_url = name, machine, member.base_url
        place.started_at = place.started_at or time.time()
        self.emit("start", unit=uid, member=name, attempt=place.attempts)
        try:
            job = member.submit(list(unit.argv), name=unit.name or uid)
            place.job_id = job["id"]
            with self._lock:
                self._live[uid] = (member, job["id"])
            final = member.wait(job["id"], poll_s=self._poll_s)
            place.returncode = final.get("returncode")
            place.state = "done" if final.get("state") == "done" else "failed"
            place.error = "" if place.ok else f"exit {place.returncode}"
        except Exception as exc:                      # noqa: BLE001
            place.state = "unreachable"
            place.error = str(exc)
        finally:
            with self._lock:
                self._live.pop(uid, None)
        place.finished_at = time.time()

    def _handle_result(self, machine: str, name: str, uid: str) -> None:
        """Count success or failure, quarantine, and requeue if retries remain."""
        place = self._results[uid]
        if place.ok:
            self._strikes[machine] = 0
            rate = self._rates.record(machine, self._kind, units=self._by_id[uid].work,
                                      seconds=place.elapsed_s)
            self.emit("done", unit=uid, member=name, seconds=place.elapsed_s, rate=rate)
            return

        self._strikes[machine] = self._strikes.get(machine, 0) + 1
        self.emit("fail", unit=uid, member=name, state=place.state, error=place.error)
        if self._strikes[machine] >= QUARANTINE_AFTER:
            wait = min(300.0, 30.0 * 2 ** (self._strikes[machine] - QUARANTINE_AFTER))
            self._cooldown[machine] = time.time() + wait
            self.emit("quarantine", member=name, seconds=wait, strikes=self._strikes[machine])

        if len(place.tried) <= self._retries and len(self._admitting(uid)) > len(place.tried):
            place.state = "pending"
            with self._lock:
                self._pending.append(uid)
        elif place.state == "pending":
            place.state = "failed"

    def worker(self, member: Member, machine: str, name: str) -> None:
        while not self._stop.is_set():
            held_until = self._cooldown.get(machine, 0.0)
            if held_until > time.time():
                if self._all_done():
                    return
                time.sleep(min(1.0, held_until - time.time()))
                continue
            uid = self.take(machine)
            if uid is None:
                if self._all_done():
                    return
                time.sleep(0.1)
                continue
            self._run_one(member, machine, name, uid)
            self._handle_result(machine, name, uid)

    def _place_units(self, snapshot: list, units: Sequence[Unit]) -> None:
        """Decide which members can run each unit; mark unplaceable ones."""
        for unit in units:
            kept, refused = eligible(list(snapshot), unit.requires)
            if unit.member:
                kept = [c for c in kept if unit.member in (c.name, c.machine)]
            self._admits[unit.id] = tuple(c.machine for c in kept)
            if not kept:
                place = self._results[unit.id]
                place.state = "unplaceable"
                place.error = "; ".join(f"{n}: {r}" for n, r in sorted(refused.items())) \
                    or "no member answered"
                place.finished_at = time.time()
                with self._lock:
                    if unit.id in self._pending:
                        self._pending.remove(unit.id)
                self.emit("unplaceable", unit=unit.id, reasons=refused)

    def _start_and_join(self, snapshot: list, worker: Callable) -> None:
        """Create threads, start them, join them, and stop live jobs on interrupt."""
        threads = [threading.Thread(target=worker, args=(c.member, c.machine, c.name),
                                       daemon=True, name=f"fanout-{c.name}-{i}")
                     for c in snapshot for i in range(max(1, c.slots))]
        for t in threads:
            t.start()
        try:
            for t in threads:
                t.join()
        except BaseException:
            self._stop.set()
            with self._lock:
                outstanding = list(self._live.items())
            for uid, (member, job_id) in outstanding:
                try:
                    member.stop(job_id)
                    self._results[uid].state = "stopped"
                except Exception:                     # noqa: BLE001
                    pass
            raise
        finally:
            self._stop.set()
            with contextlib.suppress(OSError):
                self._rates.save()

    def _finalize(self) -> list[Placement]:
        """Mark what never ran as failed and return the ordered list."""
        for place in self._results.values():
            if place.state == "pending":
                place.state = "failed"
                place.error = place.error or "never ran"
        return [self._results[u.id] for u in self._units]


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
                     rates=rates, on_event=on_event)

    bench = {machine: score for (machine, k), score in rates.as_map().items()
             if k == BENCH_KIND}
    snapshot = candidates(members, kind=kind, rates=rates.as_map(), bench=bench)

    fanout._place_units(snapshot, units)
    fanout._start_and_join(snapshot, fanout.worker)

    return fanout._finalize()
