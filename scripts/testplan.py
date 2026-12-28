"""The admission queue at one moment: who is granted next, and what the permits, the cores and the memory still allow."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import testcores
import testmemory
import testslots_policy as policy


@dataclass
class Plan:
    """The queue at one moment: requests in grant order, the permits held, the cores counted against the cap, and the memory
    left for new work."""

    waiting: list
    used: int
    """Permits held."""
    cap: int
    cores: float = 0.0
    """Cores the held permits count for (`testcores.charge`)."""
    other: float = 0.0
    """Cores of the cap that the computer's other programs take."""
    room: int | None = None
    """Bytes new work may take: the headroom less the reserve and less what running work is still expected to grow by;
    None when the machine does not say, and then memory holds nothing back."""
    limit: str = ""
    """The figure the room comes from (commit headroom, available memory, memory pressure)."""
    roles: set = field(default_factory=set)

    def idle(self, slot) -> bool:
        """Whether nothing of this request's role runs: it is admitted whatever the memory, so work always moves."""
        return slot.data.get("role", testmemory.WORK) not in self.roles

    def spare(self) -> float:
        """The cores nothing is counted for; half a core over still admits a worker."""
        return max(0.0, self.cap - self.cores - self.other + 0.5)

    def free(self) -> int:
        """The workers that may start now."""
        return min(self.cap, int(self.spare()))

    def fits(self, slot) -> int:
        """How many of the request's workers cores and memory allow. With nothing running a request gets its minimum
        however heavy it was measured, so a very heavy test runs, alone."""
        data = slot.data
        found = int(self.spare() / data.get("cores_unit", testcores.EXPECTED))
        if not self.used:
            found = max(found, data["minimum"])
        unit = data.get("unit", 0)
        if self.room is None or unit <= 0:
            return found
        held = max(0, self.room) // unit
        return min(found, max(held, data["minimum"]) if self.idle(slot) else held)

    def take(self, slot, workers: int) -> None:
        """Count a grant against the workers, the cores, the room and the roles."""
        self.used += workers
        self.cores += slot.data.get("cores_unit", testcores.EXPECTED) * workers
        self.roles.add(slot.data.get("role", testmemory.WORK))
        if self.room is not None:
            self.room -= slot.data.get("unit", 0) * workers

    def why(self, slot) -> str:
        """Why the request is not running, or an empty string when nothing holds it back."""
        data = slot.data
        free = self.free()
        cores = (f"{self.cores:.1f} of {self.cap} cores are the tests'"
                 + (f" and {self.other:.1f} other programs'" if self.other else ""))
        if free < data["minimum"]:
            return f"it needs {data['minimum']} workers and {free} of {self.cap} are free ({cores})"
        if self.fits(slot) >= data["minimum"]:
            return ""
        unit = data.get("cores_unit", testcores.EXPECTED)
        if self.spare() < unit * data["minimum"]:
            return f"cores: it was measured at {unit:.1f} a worker and {cores}"
        source = "measured" if data.get("measured") else "not yet measured"
        return (f"memory: it needs {testmemory.shown(data.get('unit', 0) * data['minimum'])} ({source}) and "
                f"{testmemory.shown(max(0, self.room or 0))} is left of the {self.limit} after the "
                f"{testmemory.shown(testmemory.reserve())} reserve and what running work will still use")


def make(slots: list, cap: int, now: float, other: float = 0.0) -> Plan:
    """The grant order of the waiting requests and the capacity in use."""
    queue = [s for s in slots if s.granted == 0]
    waiting = sorted(queue, key=lambda s: s.path) if policy.has_legacy(slots) else policy.order(queue, now)
    running = [s for s in slots if s.granted]
    plan = Plan(waiting, sum(s.granted for s in running), cap, sum(testcores.charge(s.data, now) for s in running), other,
                roles={s.data.get("role", testmemory.WORK) for s in running})
    found = testmemory.headroom()
    if found is not None:
        pending = sum(max(0, s.data.get("unit", 0) * s.granted - s.data.get("used", 0)) for s in running)
        plan.room, plan.limit = found[0] - testmemory.reserve() - pending, found[1]
    return plan


def grant(me, waiting: list, plan: Plan) -> int:
    """The workers the first waiting request takes (all that are free and fit, or its ``want``); a later one takes what the
    first cannot use, at most twice per first request. When memory holds the first back, a request whose role has nothing
    running is still admitted, so a running run is never stalled behind a run that cannot start yet."""
    path, want, minimum = me.path, me.data["want"], me.data["minimum"]
    free = plan.free()
    if not waiting or free < minimum:
        return 0
    fits = plan.fits(me)
    if fits < minimum:
        return 0
    first = waiting[0]
    if first.path != path:
        needs = first.data["minimum"]
        if free >= needs:
            if plan.fits(first) >= needs:
                return 0
            if policy.reserved(first.data, time.time()) and not plan.idle(me):
                return 0
        elif policy.reserved(first.data, time.time()):
            return 0
        first.data["backfills"] = first.data.get("backfills", 0) + 1
        first.path.write_text(json.dumps(first.data))
    me.data["granted_at"] = time.time()
    return min(free, fits, want or free)
