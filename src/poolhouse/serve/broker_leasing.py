"""A lease on a server of exactly one spec, from either broker: `take` one and `drop` it, or hold it `leased` for a block."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any

from poolhouse.serve import provenance, quant_guard
from poolhouse.serve.backend import ServerInfo, ServerSpec
from poolhouse.serve.broker_launch import Starting
from poolhouse.serve.events import Caller, Event
from poolhouse.serve.fitted import fitted, reusing_installed

if TYPE_CHECKING:
    from poolhouse.serve.manager import ServerManager

__all__ = ["Leasing"]


class Leasing:
    """Mixed into `Broker` and `RemoteBroker`, which supply `start`, `drop` and `detach` over ``manager``'s records and backends."""

    manager: ServerManager
    #: lease id -> the server this process took under it and has not let go
    taken: dict[str, ServerInfo]

    if TYPE_CHECKING:
        def start(self, spec: ServerSpec, caller: Caller | None = None, *, timeout: float | None = None,
                  options: dict[str, Any] | None = None) -> ServerInfo: ...
        def drop(self, info: ServerInfo, *, grace_s: float = 5.0) -> None: ...
        def detach(self, info: ServerInfo) -> None: ...

    def take(self, spec: ServerSpec, *, timeout: float | None = None, on_event: Event | None = None,
             say: Callable[[str], None] | None = None, reason: str = "", **how: Any) -> ServerInfo:
        """A healthy server for ``spec``, held until `drop`: one already up that fits, else a new one when the machine has the memory
        for it (`AdmissionRefused` when none comes free). ``reason`` is why, in one line; ``how`` is `Starting`'s. ``on_event`` and
        ``say`` are called by a broker running in this process and not by the machine's. A hold taken with ``yields`` is a guest's:
        it keeps the server from being reaped, and never from anyone who needs the device, who stops it (`broker_holds.keeping`)."""
        spec, _fit = fitted(reusing_installed(spec))
        guest = how.pop("yields", False)
        asked = Starting(**how)
        iq = quant_guard.mode(asked.iq or self.manager.iq)
        if iq == "block":
            quant_guard.enforce(spec.model, gpu_layers=spec.n_gpu_layers, asked=iq)
        claim = {**provenance.asked(reason), **({"yields": True} if guest else {})}
        options = asdict(replace(asked, iq=iq))
        if not asked.borrow:   # a broker from before the option refuses a key it does not know, and is asked until it hands over
            del options["borrow"]
        info = self.start(spec, Caller(on_event=on_event, say=say or self.manager.say, claim=claim),
                          timeout=timeout, options=options)
        if info.lease:
            self.taken[info.lease] = info
        return info

    @contextmanager
    def leased(self, spec: ServerSpec, *, keep: bool = False, **taking: Any) -> Iterator[ServerInfo]:
        """`take` for the length of the block. ``keep`` leaves a server started for it running when the block ends, recorded under
        its own pid as ``poolhouse serve up`` leaves one."""
        info = self.take(spec, **taking)
        try:
            yield info
        finally:
            if keep and not info.adopted:
                self.detach(info)
            else:
                self.drop(info)

    def stop_all(self, *, grace_s: float = 5.0) -> list[int]:
        """Let go of every server taken here and stop the ones this process started itself; their pids."""
        stopped = []
        for info in list(self.taken.values()):
            self.drop(info, grace_s=grace_s)
            if info.pid:
                stopped.append(info.pid)
        return stopped + self._stop_started(grace_s=grace_s)

    def _stop_started(self, *, grace_s: float) -> list[int]:
        """The servers this process started by itself: none for a broker it reaches over a socket."""
        return []
