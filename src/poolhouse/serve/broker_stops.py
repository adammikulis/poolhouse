"""How a `Broker` lets a server go: the file of who holds what, the proof asked before any stop, and the stop itself. `Broker.stop`
is the one way a server is stopped by port, whether this broker holds it or only the lease records name it."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from poolhouse.files import read_json, write_json
from poolhouse.lock import only_one
from poolhouse.ownership import recorded_servers, same_process
from poolhouse.serve import exit_guard, inuse, stopping
from poolhouse.serve.backend import ServerInfo

logger = logging.getLogger(__name__)

__all__ = ["SPARE_S", "BrokerStops"]

SPARE_S = 10.0
"""How long a server found in use, as it was about to be evicted, is left out of the next plans."""


class BrokerStops:
    """The stopping half of a `Broker`, which supplies the state it works on."""

    if TYPE_CHECKING:
        _cond: threading.Condition
        _gone: set[str]
        servers: dict[int, Any]
        held_file: Path
        manager: Any
        launcher: Any
        launchers: dict[str, Any]
        alive: Callable[[int | None], bool]
        say: Callable[[str], Any]

        def _end(self, held: Any, lease: str, *, keep_record: bool = False) -> None: ...
        def _flush_ended(self) -> None: ...
        def _stop(self, held: Any, why: str, *, asker: str = "") -> None: ...
        @staticmethod
        def _held_said(held: Any) -> str: ...

    # ------------------------------------------------------------------ the file of holders
    def _write_held(self) -> None:
        """Record who holds what, so a broker that restarts does not unload a server its
        holder is still using. Holders this broker never knew, such as those another broker over the same records wrote,
        stay while their process lives. Called with the lock held."""
        self._gone -= {lease for held in self.servers.values() for lease in held.holders}   # an id taken again is held
        with only_one(self.held_file.with_suffix(".lock"), wait=True, timeout=30.0, announce=lambda _line: None):
            kept: dict[str, Any] = {
                str(held.port): {"purpose": held.purpose, "model": held.model,
                                 "holders": {lease: list(who) for lease, who in held.holders.items()},
                                 "why": dict(held.records)}
                for held in self.servers.values() if held.holders and not held.loading}
            for port, other in self._read_held().items():
                theirs = {lease: who for lease, who in (other.get("holders") or {}).items()
                          if lease not in self._gone and self.alive(int(who[0]))}
                if not theirs:
                    continue
                entry = kept.setdefault(str(port), {**other, "holders": {}, "why": {}})
                entry["holders"] = {**theirs, **entry["holders"]}
                entry["why"] = {**{k: v for k, v in (other.get("why") or {}).items() if k in theirs}, **entry["why"]}
            write_json(self.held_file, kept)

    def _read_held(self) -> dict[int, dict[str, Any]]:
        """What the last broker recorded, by port; whatever cannot be read is nothing."""
        kept = read_json(self.held_file, {})
        out: dict[int, dict[str, Any]] = {}
        for port, entry in (kept.items() if isinstance(kept, dict) else ()):
            if str(port).isdigit() and isinstance(entry, dict):
                out[int(port)] = entry
        return out

    # ------------------------------------------------------------------ letting go
    @staticmethod
    def _hand_to(holder: int, server: int | None) -> None:
        """A server another process holds does not end with this one: its holders and the lease record say who may stop it."""
        if holder != os.getpid():
            exit_guard.release(server)

    def _in_use(self, held: Any, *, asker: int = 0) -> str:
        """Why ``held`` counts as in use by any record or by a request on it (`inuse.why_in_use`); empty only when shown unused."""
        if not held.pid:
            return "its process is not known"
        entry = recorded_servers(self.manager.state_file).get(held.port) or {}
        asking = inuse.Asking(dict(held.holders), set(self._gone) | held.guests(), asker, self.alive)
        return inuse.why_in_use(held.port, {**entry, "pid": held.pid}, self.manager.state_file, asking)

    def _keep(self, held: Any, why: str) -> None:
        """Take ``held``, which was about to be stopped and is in use, back among the servers."""
        with self._cond:
            held.idle_since = time.monotonic()
            self.servers.setdefault(held.port, held)
            self._write_held()
            self._cond.notify_all()
        self.say(f"port {held.port}: left running: {why}")

    def _all_unused(self, placeholder: Any, evicted: list[Any], asker: int) -> bool:
        """Whether every server about to be evicted for ``placeholder`` is shown unused. When one is in use none is stopped and
        nothing starts: the placeholder is let go, all of them are taken back, and the one in use is not picked for `SPARE_S`."""
        found = {held.port: why for held in evicted if (why := self._in_use(held, asker=asker))}
        if not found:
            return True
        with self._cond:
            if self.servers.get(placeholder.port) is placeholder:
                del self.servers[placeholder.port]
            for held in evicted:
                if held.port in found:
                    held.spared = (time.monotonic() + SPARE_S, found[held.port])
                self.servers.setdefault(held.port, held)
            self._write_held()
            self._cond.notify_all()
        for port, why in found.items():
            self.say(f"port {port}: left running: {why}")
        return False

    def forget(self, port: int, pid: int | None) -> None:
        """Drop every copy this broker keeps of the record of ``port`` naming ``pid``, so that none is written back. Nothing
        is signalled."""
        with self._cond:
            launchers = [self.launcher, *self.launchers.values()]
        for launcher in launchers:
            launcher.manager.drop_record(port, pid)

    def stop(self, port: int, why: str = "", *, force: bool = False) -> dict[str, Any]:
        """Stop the server on ``port`` because ``why``. Left running while anyone holds it or a request is on it, unless ``force``,
        and while it loads, when there is no process to end yet. A server this broker does not hold is stopped from its lease
        record; ``unknown`` in the answer: neither names a process to stop on the port."""
        with self._cond:
            held = self.servers.get(port)
        if held is None:
            return self._stop_recorded(port, why, force=force)
        with self._cond:
            if not held.ours:
                return {"stopped": False, "why": f"port {port} was not started through poolhouse"}
            if held.loading:
                return {"stopped": False, "why": f"port {port} is still loading; stop it once it is up"}
            if held.kept() and not force:
                return {"stopped": False, "why": self._held_said(held)}
        if not force and (used := self._in_use(held)):
            return {"stopped": False, "why": f"port {port}: {used}"}
        with self._cond:
            if self.servers.get(port) is not held or ((held.kept() or held.loading) and not force):
                return {"stopped": False, "why": f"port {port} was taken while it was being stopped"}
            cut = self._held_said(held) if held.holders else ""
            self.servers.pop(port)
            for lease in list(held.holders):
                self._end(held, lease)
            self._write_held()
            self._cond.notify_all()
        self._flush_ended()
        said = why or ("asked to stop it" if cut else "asked to stop it and nothing uses it")
        self._stop(held, f"{said}, cutting off: {cut}" if cut else said)
        return {"stopped": True, "port": port, "model": held.model}

    def _stop_recorded(self, port: int, why: str, *, force: bool) -> dict[str, Any]:
        """`stop` for a server only the lease records name: the process is signalled only while it is still the one the record was
        written for, never an unmanaged one, and its record goes once the process has ended."""
        unknown = {"stopped": False, "unknown": True, "why": f"nothing the broker knows is on port {port}"}
        entry = recorded_servers(self.manager.state_file).get(port)
        if entry is None or entry.get("unmanaged") or not same_process(entry):
            return unknown
        if not force and (used := inuse.why_in_use(port, entry, self.manager.state_file, inuse.Asking(alive=self.alive))):
            return {"stopped": False, "why": f"port {port}: {used}"}
        pid = int(entry["pid"])
        inuse.stopped(port, pid, why or "asked to stop it, and no broker holds it")
        stopping.stop_server(self.manager.children, port, pid)
        if stopping.runs_on(entry) is None:
            self.manager.drop_record(port, pid)
        return {"stopped": True, "port": port, "model": str(entry.get("model") or "")}

    def _end_server(self, info: ServerInfo, *, grace_s: float = 5.0, why: str = "its owner let it go") -> None:
        """Stop a server this process started. Adopted servers are left running. ``why`` empty: the caller has recorded the stop."""
        if info.adopted:
            logger.debug("not stopping %s: we adopted it", info.base_url)
            return
        records = self.manager
        if why:
            inuse.stopped(info.port, info.pid, why)
        stopping.stop_server(records.children, info.port, records.proven(info.port, info.pid), proc=info.process, grace_s=grace_s)
        records.forget(info.port)
        if info.pid and not records.proven(info.port, info.pid):   # ended, or never that process
            records.drop_record(info.port, info.pid)

    def _stop_started(self, *, grace_s: float) -> list[int]:
        """Stop every server this process started and still records, then end what is left of its children."""
        stopped = [int(entry["pid"]) for entry in self.manager.started()
                   if self.stop(int(entry.get("port") or 0), "the process that started it is closing", force=True)["stopped"]]
        self.manager.drop_all(grace_s=grace_s)
        return stopped
