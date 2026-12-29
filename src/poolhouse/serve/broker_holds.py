"""What a broker holds besides servers: the GPU claim of a training run, the cores of the test runners, and its leases in the node's table."""

from __future__ import annotations

import contextlib
import math
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

import psutil

from poolhouse import leasetable, procscan
from poolhouse.node_health import Refused
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission, node_memory
from poolhouse.serve.broker_lifecycle import admitted

__all__ = ["GPU_CLAIM", "JOB_CLAIM", "MODEL_START", "POLL_S", "BrokerHolds", "keeping"]

POLL_S = 0.5
GPU_CLAIM = "gpu-training"
JOB_CLAIM = "gpu-job"
"""A schedule's reservation of the device, held by the job's process. It is granted only while nothing is in use; while it
is held, only that process and what runs under it may start or lease a model server or claim the GPU. It holds nothing in the
node's table, so the job's own steps take the GPU as they always do."""
MODEL_START = "gpu-model-start:"
"""The prefix of a claim that reserves a native model start until its server lease is recorded."""


def keeping(server: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The holders of ``server``, a row of the broker's status, whose use keeps it from others: all but the guests' (``yields``)."""
    return [one for one in server.get("holders") or [] if not one.get("yields")]


class BrokerHolds:
    """The claims, the cores and the node leases of a `Broker`, which supplies the state they work on."""

    if TYPE_CHECKING:
        _cond: threading.Condition
        claims: dict[str, dict[str, Any]]
        claim_waiters: dict[str, dict[str, Any]]
        cores: dict[str, tuple[int, int, float]]
        cpus: int
        servers: dict[int, Any]
        table: leasetable.Table
        alive: Callable[[int | None], bool]
        manager: Any

        def adopt(self) -> list[Any]: ...
        @staticmethod
        def _held_said(held: Any) -> str: ...
        def _end(self, held: Any, lease: str) -> None: ...
        def _flush_ended(self) -> None: ...
        def _write_held(self) -> None: ...
        def _stop(self, held: Any, why: str) -> None: ...

    @admitted
    def claim(self, name: str, pid: int, info: Mapping[str, Any], *,
              timeout: float | None = 0.0, connected: Callable[[], bool] | None = None) -> dict[str, Any]:
        """Claim for this process generation; None waits until admission or cancellation."""
        if timeout is not None and not math.isfinite(timeout):
            raise ValueError("A claim wait must be finite or explicitly unbounded.")
        waiter = {"name": name, "pid": pid, "started": procscan.started_at(pid), "info": dict(info), "since": time.time()}
        if not self._waiter_alive(waiter, connected):
            raise RuntimeError("The compute requester is no longer connected or cannot prove its process identity.")
        exclusive = name in (GPU_CLAIM, JOB_CLAIM)
        if exclusive:
            self.adopt()
            with self._cond:   # when nothing but a guest is in the way, its requests must not keep the device from the claim either
                alone = self.gpu_blocker(pid) is None and not any(s.loading or s.unmanaged or s.kept() for s in self.servers.values())
            if alone:
                self._end_guests()
        deadline = None if timeout is None else time.monotonic() + timeout
        ticket = uuid.uuid4().hex
        with self._cond:
            self.claim_waiters[ticket] = waiter
            try:
                got = self._await_claim(ticket, deadline, connected)
            finally:
                self.claim_waiters.pop(ticket, None)
                self._cond.notify_all()
        if exclusive and got["granted"]:
            self._end_guests()   # one that took a server while the claim waited
        return got

    def _end_guests(self) -> None:
        """Stop each server that only guests hold, ending their holds."""
        with self._cond:
            gone = [held for held in self.servers.values() if held.ours and not held.loading and held.holders and not held.kept()]
            for held in gone:
                for lease in list(held.holders):
                    self._end(held, lease)
                del self.servers[held.port]
            if gone:
                self._write_held()
                self._cond.notify_all()
        self._flush_ended()
        for held in gone:
            self._stop(held, "the owner of this device claimed it, and only a guest held it")

    def _claim_alive(self, held: Mapping[str, Any]) -> bool:
        return bool(held.get("started") is not None and self.alive(held["pid"])
                    and procscan.started_at(held["pid"]) == held["started"])

    def gpu_blocker(self, pid: int) -> dict[str, Any] | None:
        """The claim that keeps ``pid`` off the GPU: a live GPU claim, else a job's reservation ``pid`` does not run under.
        Called with the lock held."""
        training = self.claims.get(GPU_CLAIM)
        if training and self._claim_alive(training):
            return training
        return self.reserved_out(pid)

    def reserved_out(self, pid: int) -> dict[str, Any] | None:
        """The job's reservation that keeps ``pid`` out, None when there is none or ``pid`` runs under its holder. What it keeps
        out is not in line: nothing waiting for the job to end stands in front of the job's own steps. Called with the lock held."""
        reserved = self.claims.get(JOB_CLAIM)
        if reserved and self._claim_alive(reserved) and not _under(pid, reserved["pid"]):
            return reserved
        return None

    def _waiter_alive(self, waiter: Mapping[str, Any], connected: Callable[[], bool] | None) -> bool:
        try:
            return self._claim_alive(waiter) and (connected is None or connected())
        except OSError:
            return False

    def _await_claim(self, ticket: str, deadline: float | None, connected: Callable[[], bool] | None) -> dict:
        waiter = self.claim_waiters[ticket]
        name, pid = waiter["name"], waiter["pid"]
        while True:
            if not self._waiter_alive(waiter, connected):
                raise RuntimeError("The queued compute request was cancelled or its process identity changed.")
            held = self.claims.get(name)
            if held and held["pid"] == pid and self._claim_alive(held):
                if held["info"] != waiter["info"]:
                    raise ValueError("This process already holds that claim for different work.")
                return {"granted": True, **held}
            exclusive = name in (GPU_CLAIM, JOB_CLAIM)
            busy = next((server for server in self.servers.values()
                         if server.loading or server.unmanaged or server.kept()), None) if exclusive else None
            starting = next((value for key, value in self.claims.items()
                             if key.startswith(MODEL_START) and self.alive(value["pid"])), None) if exclusive else None
            blocker = self.gpu_blocker(pid) if exclusive else None
            first = next((key for key, value in self.claim_waiters.items() if value["name"] == name
                          and (name != GPU_CLAIM or not self.reserved_out(value["pid"]))), None)
            if first == ticket and busy is None and starting is None and blocker is None and (
                    held is None or not self._claim_alive(held)):
                lease = self._gpu_for(name, pid)
                if lease is not None:
                    if not self._waiter_alive(waiter, connected):
                        if lease:
                            self.table.release(lease)
                        raise RuntimeError("The compute requester disappeared before admission.")
                    self.claims[name] = {**{key: waiter[key] for key in ("pid", "started", "info", "since")}, "lease": lease,
                                         **({"reserves_device": True} if name == JOB_CLAIM else {})}
                    return {"granted": True, **self.claims[name]}
                held = {"pid": 0, "info": {"purpose": "a request or another claim holds the GPU"}, "since": time.time()}
            if busy is not None:
                holder = next(iter(busy.holders.values()), (busy.pid or 0, "loading model"))
                held = {"pid": holder[0], "info": {"purpose": self._held_said(busy)}, "since": time.time()}
            elif starting is not None:
                held = starting
            elif blocker is not None:
                held = blocker
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                return {"granted": False, **(held or {"pid": 0, "info": {"purpose": "an earlier claim is queued"}})}
            self._cond.wait(POLL_S if left is None else min(left, POLL_S))

    def _gpu_for(self, name: str, pid: int) -> str | None:
        """The id of the node's lease of the GPU for the claim ``name`` of ``pid`` ("" for a claim that holds nothing of the node's),
        or None when the GPU is in use. A job's reservation takes the lease to prove the GPU is free and gives it back at once."""
        if name not in (GPU_CLAIM, JOB_CLAIM):
            return ""
        got = self.table.acquire([leasetable.gpu()], leasetable.Terms(tag=f"claim.{name}", pid=pid, ttl_s=admission.KEEP_S, wait=False))
        if got["state"] != "held":
            return None
        if name == JOB_CLAIM:
            self.table.release(str(got["id"]))
            return ""
        return str(got["id"])

    def unclaim(self, name: str, pid: int) -> bool:
        """Let go of ``name`` if ``pid`` holds it."""
        with self._cond:
            held = self.claims.get(name)
            if held is None or held["pid"] != pid or (not name.startswith(MODEL_START) and not self._claim_alive(held)):
                return False
            del self.claims[name]
            self._cond.notify_all()
        if held.get("lease"):
            with contextlib.suppress(Refused, OSError):
                self.table.release(held["lease"])
        return True

    @admitted
    def take_cores(self, pid: int, want: int) -> dict[str, Any]:
        """Cores for ``pid`` to run tests on: ``want`` at most, what is free at least one.

        Never refuses and never waits -- a suite that cannot have what it asked for runs
        narrower rather than queueing.
        """
        with self._cond:
            self.cores = {k: v for k, v in self.cores.items() if self.alive(v[0])}
            taken = sum(cores for _, cores, _ in self.cores.values())
            cores = max(1, min(max(1, want), self.cpus - taken))
            lease = uuid.uuid4().hex
            self.cores[lease] = (pid, cores, time.time())
            return {"lease": lease, "cores": cores, "cpus": self.cpus, "taken": taken}

    def give_back_cores(self, lease: str) -> bool:
        """Let go of a core grant. False when nothing held it."""
        with self._cond:
            return self.cores.pop(lease, None) is not None

    def _counted(self, proc: Mapping[str, Any]) -> None:
        """Hold the memory an unmanaged server takes in the node's table until its process ends, so a start is admitted beside it.
        Its size is counted in steps of 256 MiB, so a server that grows a little is still the same lease."""
        step = 256 * admission.MIB
        mb = -(-int(proc.get("rss") or 0) // step) * step // admission.MIB
        if mb:
            with contextlib.suppress(Refused, OSError):
                self.table.acquire([leasetable.memory(mb)], leasetable.Terms(
                    tag=f"unmanaged.{proc['port']}.{proc['pid']}", pid=int(proc["pid"]), ttl_s=admission.KEEP_S, wait=False))

    @admitted
    def keep_leases(self) -> None:
        """Renew what this broker holds in the node's table: the lease of every live server on the registry (taken again when the
        node holds none) and of every claim."""
        for port, entry in recorded_servers(self.manager.state_file).items():
            if self.alive(entry.get("pid")):
                node_memory.keep(self.table, port, entry)
        with self._cond:
            leases = [held["lease"] for held in self.claims.values() if held.get("lease")]
        for lease in leases:
            with contextlib.suppress(Refused, OSError):
                self.table.renew(lease, ttl_s=admission.KEEP_S)


def _under(pid: int, holder: int) -> bool:
    """Whether the process ``pid`` is ``holder`` or runs under it."""
    if pid == holder:
        return True
    try:
        return any(parent.pid == holder for parent in psutil.Process(pid).parents())
    except (psutil.Error, ValueError):
        return False
