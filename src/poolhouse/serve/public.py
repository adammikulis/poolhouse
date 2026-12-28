"""The public side of serving, `ph.serve.up/down/status` (docs/api.md): a model server held under a broker lease.

`up` asks this device's broker for a server of a model and holds the lease in a detached process until `down`, the
idle timeout, or the holder's death; two `up`s of the same shape share one server. Nothing starts a server
without the lease: the broker admits it against the memory the device lets a model use, queues it when memory
is short, and picks the port.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass

from poolhouse import hub
from poolhouse.ownership import lease_file, recorded_servers, same_process
from poolhouse.serve import broker_wire, holding
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.fitted import fitted
from poolhouse.serve.holding import Hold
from poolhouse.serve.manager import ServerManager, manager_for
from poolhouse.serve.resolving import resolve_spec

__all__ = ["Served", "down", "held", "status", "stop_all_servers", "up"]


@dataclass(frozen=True, slots=True)
class Served:
    """A leased model server."""

    lease: str
    model: str
    state: str
    """``ready``, ``queued`` (memory is short; it starts when it frees) or ``starting``."""
    base_url: str
    """The OpenAI-compatible root, such as ``http://127.0.0.1:8080``; empty until ready."""
    port: int
    context: int
    parallel: int
    adopted: bool = False
    """True when an earlier `up` of the same shape already held the server."""


def _served(h: Hold) -> Served:
    return Served(h.id, h.model, h.status, h.base_url, h.port, h.context, h.parallel, h.adopted)


def up(model: str, *, context: int = 0, parallel: int = 0, wait: bool = True,  # noqa: PLR0913 - the model, its size, whether to wait, why and its pictures
       reason: str = "", mmproj: str = "") -> Served:
    """Lease a server of ``model`` (a path, a file name found in the Hub cache, or ``hf:owner/repo/file.gguf``).

    ``context`` is tokens across all slots (0 for the largest this machine holds safely for the model and the slots)
    and ``parallel`` the slots (0 for one). With ``wait``
    this returns when the server is ready; without, it returns at once with state ``queued`` when memory is
    short. ``reason`` is one line saying why, kept in the lease's record. Raises `poolhouse.Error` when the
    request is refused, saying what would fit. ``mmproj="auto"`` asks for pictures (prompt reuse is then off), a path or
    ``hf:`` reference names a projector and ``"none"`` serves text only; left empty, the shipped one is loaded if it fits.
    """
    return held(model, (context, parallel), holding.Terms(wait_s=600.0, wait=wait, reason=reason), mmproj)


def held(model: str, size: tuple[int, int], terms: holding.Terms, mmproj: str = "", *, ahead: int | None = None) -> Served:
    """`up` with every one of the hold's ``terms`` (its idle time too), ``size`` as ``(context, parallel)`` and the vision projector ``mmproj``
    asked for (as in `up`); the weight is worked out here. ``ahead`` is the tokens the multi-token head guesses ahead (None leaves the
    server's own default)."""
    found = str(hub.located(model) or model)
    asked = ServerSpec(model=found)
    spec_in = ServerSpec(model=found, context=size[0] or asked.context, parallel=size[1] or asked.parallel, mmproj=mmproj or None,
                         spec_draft_max=ahead)
    manager = manager_for()
    spec = fitted(resolve_spec(spec_in, manager=manager).spec)[0]
    weight = holding.check_fits(spec, ask=model)
    return _served(holding.up(spec, manager=manager, say=lambda _line: None, terms=dataclasses.replace(terms, weight=weight)))


def down(target: str) -> list[str]:
    """Release the lease named by ``target``: a lease id, a port, or part of a model name. The server stops when
    no other lease uses it. Returns the ids released (none when nothing matched)."""
    found = [h for h in holding.holds() if h.id == target] or holding.target(target)
    return [released.id for released, *_ in holding.down(found, manager=manager_for())]


def status() -> list[Served]:
    """The leases held through `up` on this device whose holder is running."""
    return [_served(h) for h in holding.holds()]


def stop_all_servers() -> list[int]:
    """Stop every model server recorded on this machine by any live owner, and drop the records of those that have gone; an
    unmanaged one is left. Returns the pids of those stopped."""
    state_file = lease_file()
    manager = ServerManager(state_file=state_file)
    broker = broker_wire.records_broker(manager)
    stopped = []
    for port, entry in sorted(recorded_servers(state_file).items()):
        pid = entry.get("pid")
        if entry.get("unmanaged") or not isinstance(pid, int):
            continue
        if not same_process(entry):
            manager.drop_record(port, pid)
        elif broker.stop(port, "every recorded server was asked to stop", force=True)["stopped"]:
            stopped.append(pid)
    return stopped
