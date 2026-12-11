"""What `ServerManager` does before a process is started: reuse a server that already fits, wait for one that is loading, take the
memory and the slot for it from the node's lease table, stop what a dead process left running, and take in an unmanaged server
when the setting allows it.

The look at the records and the write of the pending record happen under one file lock beside the lease file, so two processes
asking at the same moment see each other's records; the memory is the node's to give, and a start that waits for it waits outside
the lock.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from poolhouse import leasetable
from poolhouse.client import is_healthy, reported_models
from poolhouse.client.health import refuses_key, serving_params
from poolhouse.node_health import Refused
from poolhouse.ownership import recorded_servers, same_process
from poolhouse.serve import admission, engines, inuse, ledger, node_memory, projector, unmanaged
from poolhouse.serve.backend import Lease, ServerBackend, ServerFailed, ServerInfo, ServerSpec
from poolhouse.serve.events import Event, emit
from poolhouse.serve.leases import merge_state, orphaned
from poolhouse.serve.matching import model_matches, serving_mismatch
from poolhouse.serve.ports import DEFAULT_HOST
from poolhouse.serve.process import kill_process_tree

__all__ = ["Admitting"]

logger = logging.getLogger(__name__)

POLL_S = 0.25


class Admitting:
    """The admission half of `ServerManager`: it reads and writes the manager's records."""

    state_file: Path
    say: Callable[[str], None] | None
    table: leasetable.Table
    if TYPE_CHECKING:
        _mine: dict[str, dict]

        def _exclusive(self) -> AbstractContextManager[None]: ...
        def _load(self) -> dict: ...
        def _write(self, state: dict) -> None: ...
        def _save(self) -> None: ...
        def _pending(self, spec: ServerSpec, *, lease: str = "", est_mb: int = 0, spare_mb: int = 0) -> Lease: ...
        def backend_for(self, spec: ServerSpec) -> ServerBackend: ...
        def adopt(self, spec: ServerSpec) -> ServerInfo | None: ...
        def _port_lock(self, port: int) -> threading.Lock: ...

    def _admitted(self, spec: ServerSpec, *, on_event: Event | None = None, reuse: bool = False, load_s: float = 0.0,
                  asked: ServerSpec | None = None, shared: ServerSpec | None = None) -> Lease | ServerInfo:
        """The record for a server about to start, written once the machine's ledger and the node have given it the memory and the
        slot; or, with ``reuse``, the running server that already serves ``shared`` (``spec`` as it is counted and compared, where
        its projector is not), or ``asked``, what the lease asked for before a draft head was chosen for it.

        The ledger (`poolhouse.serve.ledger`, the records every process writes: the core's servers among them) is asked first and
        its reservation written in the same step as the look, so a core server starting at the same moment sees this one. The
        node is asked next, for its queue and the memory it leases to work that is not a server. Waits while a server that would
        serve ``spec`` is still loading (up to ``load_s``) and while either holds the memory for the servers up; raises
        `AdmissionRefused` when it could never fit or no room comes free in `admission.wait_s()`.
        """
        told = self.say or logger.info
        began = time.monotonic()
        memory_until = began + admission.wait_s()
        wanted = engines.wanted_bytes(shared or spec)
        need = -(-wanted // admission.MIB)
        # a projector ``spec`` holds that ``shared`` does not is kept beside the memory servers are admitted against
        spare = -(-projector.held_bytes(spec.mmproj) // admission.MIB) if shared and spec.mmproj and not shared.mmproj else 0
        ledger.never_fits(spec.model, need)
        request: dict | None = None
        reserved = handed = False
        waiting = last = ""
        try:
            while True:
                with ledger.reserving(self.state_file):
                    records = recorded_servers(self.state_file)
                    found, loading = (self._compatible(shared or spec, records, on_event) if reuse
                                      else (None, False))
                    if found is None and reuse and asked is not None:
                        found = self._compatible(asked, records, on_event)[0]
                    if found is not None:
                        return found
                    if not loading or time.monotonic() - began >= load_s:
                        room, said = ledger.fits(records, need, besides=spec.port)
                        if not reserved and room:
                            self._pending(spec, lease="", est_mb=need, spare_mb=spare)
                            reserved = True
                        if reserved:
                            request = request or node_memory.ask(self.table, spec, wanted, pid=os.getpid(),
                                                                 ttl_s=int(load_s) + admission.KEEP_S)
                            if request["state"] == "held":
                                handed = True
                                return self._pending(spec, lease=request["id"], est_mb=need, spare_mb=spare)
                            waiting = f"waiting for memory -- {node_memory.said(self.table, wanted)}"
                        else:
                            waiting = f"waiting for memory -- {said}"
                        self._stop_leaked(records, told)
                        if time.monotonic() >= memory_until:
                            raise admission.AdmissionRefused(
                                f"port {spec.port}: {node_memory.said(self.table, wanted) if reserved else said}; no memory came "
                                f"free in {admission.wait_s():.0f}s ({admission.ENV_WAIT} sets the wait)")
                    else:
                        waiting = "waiting for a server that serves it to finish loading"
                if waiting != last:
                    told(f"port {spec.port}: {waiting}")
                    last = waiting
                request = self._polled(request)
        finally:
            if not handed:
                if request is not None:
                    with contextlib.suppress(OSError, Refused):
                        self.table.release(request["id"])
                if reserved:
                    self._mine.pop(str(spec.port), None)
                    self._save()

    def _polled(self, asked: dict | None) -> dict | None:
        """The request for memory after a short wait on it, or after a short sleep when there is none; None when the node dropped it."""
        if asked is None:
            time.sleep(POLL_S)
            return None
        try:
            return self.table.wait(asked["id"], POLL_S)
        except Refused:
            return None

    def _bound(self, lease: str, pid: int | None) -> None:
        """Bind the node's lease of a server to the server's process, so the memory comes back when it ends."""
        if lease and pid:
            try:
                self.table.renew(lease, ttl_s=admission.KEEP_S, pid=pid)
            except (Refused, OSError) as why:
                logger.warning("the lease %s of the server (pid %s) was not bound to it: %s", lease, pid, why)

    def _given_back(self, entry: dict | None) -> None:
        """Give the node the lease an entry of the registry holds; the node ends it with the server's process anyway."""
        if entry and entry.get("lease"):
            with contextlib.suppress(Refused, OSError):
                self.table.release(str(entry["lease"]))

    def _record_of(self, port: int, pid: int | None) -> dict | None:
        """The record naming ``pid`` as the server on ``port``: this manager's own entry, else the one on file."""
        found = (self._mine.get(str(port)), self._load().get(str(port)))
        return next((one for one in found if isinstance(one, dict) and one.get("pid") == pid), None)

    def _proven(self, port: int, pid: int | None) -> int | None:
        """``pid`` while a record names it as the server on ``port`` and `ownership.same_process` holds for that record, else
        None: a stored number may be anybody's by now, so only a proven one is signalled."""
        record = self._record_of(port, pid)
        return pid if record and same_process(record) else None

    def drop_record(self, port: int, pid: int | None) -> None:
        """Take the record of ``port`` naming ``pid`` out of this manager and off the file, whoever wrote it. Nothing is signalled."""
        own = self._mine.get(str(port))
        if own is not None and own.get("pid") == pid:
            self._given_back(self._mine.pop(str(port)))
        self._given_back(ledger.forget(self.state_file, port, pid))

    def _stop_leaked(self, records: dict[int, dict], told: Callable[[str], None]) -> bool:
        """Stop every server whose leasing process has gone; whether any was."""
        stopped = False
        for port, entry in records.items():
            if orphaned(entry) and not inuse.why_in_use(port, entry, self.state_file):
                told(f"port {port}: stopping the server (pid {entry['pid']}) left running "
                     f"by pid {entry['owner_pid']}, which has exited")
                inuse.stopped(port, entry["pid"], f"nothing uses it, pid {entry['owner_pid']} that leased it has exited and its memory is wanted")
                kill_process_tree(int(entry["pid"]))
                stopped = True
        if stopped:
            self._save()
        return stopped

    def _compatible(self, spec: ServerSpec, records: dict[int, dict],
                    on_event: Event | None = None) -> tuple[ServerInfo | None, bool]:
        """``(a running server on another port that serves spec as asked, whether one that
        would is still loading)``."""
        loading = False
        if spec.private:   # a private server is a process of its own, never one that was already up
            return None, loading
        for port, entry in records.items():
            if (entry.get("private") or port == spec.port or not admission.live(entry)
                    or not model_matches(str(entry.get("model") or ""), spec.model)):
                continue
            if entry.get("pending"):
                loading = loading or admission.pending_serves(spec, entry)
                continue
            base_url = f"http://{DEFAULT_HOST}:{port}"
            if not is_healthy(base_url, timeout=1.0) or refuses_key(base_url):
                continue
            shape = replace(spec, port=port)
            mismatch = serving_mismatch(shape, reported_models(base_url), serving_params(base_url))
            if admission.compatible(shape, entry, mismatch):
                logger.info("reusing the server on %s for %s", base_url, spec.model)
                emit(on_event, "ready", port=port, adopted=True)
                return ServerInfo(base_url=base_url, port=port, pid=entry.get("pid"),
                                  backend=str(entry.get("backend") or ""), adopted=True), False
        return None, loading

    def _reusable(self, spec: ServerSpec, *, on_event: Event | None = None) -> ServerInfo | None:
        """A running server on another port that serves ``spec`` as asked, else ``None``."""
        return self._compatible(spec, recorded_servers(self.state_file), on_event)[0]

    def _already_up(self, spec: ServerSpec, *, on_event: Event | None = None, roam: bool = True) -> ServerInfo:
        """The running server that serves ``spec``, on its port or, with ``roam``, another; `ServerFailed` when none does.
        Nothing is started, grown or stopped."""
        with self._port_lock(spec.port):
            found = self.adopt(spec) or (self._reusable(spec, on_event=on_event) if roam else None)
        if found is None:
            raise ServerFailed(f"no server already up serves what port {spec.port} was asked for, and this lease starts none")
        return found

    def register_unmanaged(self, port: int, seen: unmanaged.Examined) -> None:
        """Put the examined server on ``port`` in the registry as one poolhouse does not own."""
        with self._exclusive():
            state = merge_state(self._load(), self._mine, os.getpid())
            state[str(port)] = unmanaged.adopt_entry(port, seen)
            self._write(state)

    def _unmanaged_on(self, spec: ServerSpec, told: Callable[[str], None]) -> ServerInfo | None:
        """The server poolhouse did not start that listens on ``spec.port``, taken into the
        registry when the adoption setting allows it and it passes every check; else
        ``None``."""
        how = unmanaged.mode()
        if how == "off" or spec.private:
            return None
        seen = unmanaged.examine(spec.port)
        if not seen.ok:
            told(f"port {spec.port}: not adopting the server there -- {seen.why}")
            return None
        base_url = f"http://{DEFAULT_HOST}:{spec.port}"
        if refuses_key(base_url):
            told(f"port {spec.port}: not adopting pid {seen.pid} -- it refuses this build's key")
            return None
        mismatch = serving_mismatch(spec, reported_models(base_url), serving_params(base_url))
        if other := admission.engine_difference(spec.engine, {}):   # a server found running is a llama-server
            mismatch.append(other)
        if mismatch:
            told(f"port {spec.port}: not adopting pid {seen.pid} -- " + "; ".join(mismatch))
            return None
        what = f"pid {seen.pid} on port {spec.port} serving {Path(seen.model).name or '?'}"
        self.register_unmanaged(spec.port, seen)
        told(f"port {spec.port}: adopted {what} (setting {unmanaged.ENV}={how}); poolhouse "
             "queues its requests and counts its memory, and never stops it")
        logger.warning("adopted unmanaged server: pid=%s port=%s model=%s by pid %s",
                       seen.pid, spec.port, seen.model, os.getpid())
        return ServerInfo(base_url=base_url, port=spec.port, pid=seen.pid,
                          backend=self.backend_for(spec).name,
                          adopted=True)
