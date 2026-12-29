"""This machine's model servers: which backend serves what, the records of the ones up (`ServerManager`), and `serve`. Starting,
growing and stopping them is the broker's (`poolhouse.serve.broker`)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Any

import psutil

from poolhouse import leasetable, serverkeys
from poolhouse.client import is_healthy, reported_models
from poolhouse.client.chat import forget_server
from poolhouse.client.health import refuses_key, serving_params
from poolhouse.files import write_json
from poolhouse.lock import only_one
from poolhouse.node_health import Refused
from poolhouse.ownership import lease_file, same_process
from poolhouse.serve import (
    admission,
    engines,
    exit_guard,
    inuse,
    kvcache,
    ledger,
    llamacpp_provider,
    quant_guard,
    unmanaged,
)
from poolhouse.serve.backend import (
    Lease,
    LlamaServerBackend,
    ServerBackend,
    ServerFailed,
    ServerInfo,
    ServerSpec,
)
from poolhouse.serve.children import Children, Exit
from poolhouse.serve.events import Event
from poolhouse.serve.leases import merge_state
from poolhouse.serve.matching import serving_mismatch
from poolhouse.serve.mlx_tree import MlxTreeBackend
from poolhouse.serve.mlxref import is_mlx
from poolhouse.serve.ports import DEFAULT_HOST, free_port, reclaim_port
from poolhouse.serve.process import measuring, self_or_ancestor
from poolhouse.serve.resolving import resolve_spec

logger = logging.getLogger(__name__)


class Measuring(ServerFailed):
    """A measurement holds the card, so no second model is loaded onto it."""


ASKING: ContextVar[int] = ContextVar("poolhouse_serve_asking", default=0)
"""The pid of the process a broker is starting a server for."""


def measurement_on_the_card() -> dict[str, Any] | None:
    """The measurement holding the bench's lock, or None when nothing is or this process
    or the process being served for is the holder."""
    held = measuring()
    if not held or self_or_ancestor(held.get("pid")):
        return None
    asker = ASKING.get()
    if asker and (held.get("pid") == asker or _descends_from(asker, held.get("pid"))):
        return None
    return held


def _descends_from(pid: int, ancestor: Any) -> bool:
    """Whether ``ancestor`` is one of the processes that started ``pid``."""
    try:
        return any(p.pid == ancestor for p in psutil.Process(pid).parents())
    except psutil.Error:
        return False


def measurement_said(held: dict[str, Any]) -> str:
    """The measurement named for a message: its command, its pid and when it started."""
    argv = " ".join(str(a) for a in (held.get("argv") or []))
    what = f"python -m poolhouse.bench {argv}" if argv else "a measurement that wrote no record of itself"
    since = f", started {held['started']}" if held.get("started") else ""
    return f"{what} (pid {held.get('pid')}){since}"


class ServerManager:
    """The backends and records of this machine's model servers, one record per port, shared across this machine."""

    def __init__(
        self,
        backend: ServerBackend | None = None,
        *,
        state_file: Path | None = None,
        broker: Any = None,
        stop_on_exit: bool = True,
        table: leasetable.Table | None = None,
    ) -> None:
        self.stop_on_exit = stop_on_exit
        self.table = table or leasetable.default()
        self.iq = ""
        self.backend = backend or LlamaServerBackend()
        self.tree: ServerBackend = MlxTreeBackend()
        self._format_backends: dict[str, ServerBackend] = {}
        self.state_file = state_file or lease_file()
        self.say: Callable[[str], None] | None = None
        self._broker = broker
        self._mine: dict[str, dict] = {}
        self.children = Children()
        self._lock = threading.Lock()
        self._port_locks: dict[int, threading.Lock] = {}

    def backend_for(self, spec: ServerSpec) -> ServerBackend:
        """The backend that serves ``spec``: the engine it names, tree decoding for MLX
        weights, anything else this manager's own."""
        if engine := engines.named(spec.engine):
            return engine.sandboxing(self.backend.sandboxed)
        if is_mlx(spec.model):
            return self.tree
        return llamacpp_provider.for_model(self.backend, spec.model, self._format_backends)

    def with_backend(self, backend: ServerBackend) -> ServerManager:
        """A manager over ``backend`` that shares this one's records and processes."""
        other = ServerManager(backend, state_file=self.state_file, broker=self._broker,
                              stop_on_exit=self.stop_on_exit, table=self.table)
        other._mine, other.children = self._mine, self.children
        other._lock, other._port_locks = self._lock, self._port_locks
        other.tree = self.tree
        return other

    @property
    def broker(self) -> Any:
        """The broker that starts, shares, grows and stops the servers over these records."""
        if self._broker is None:
            from poolhouse.serve.broker_wire import broker_for  # broker_wire imports this module

            self._broker = broker_for(self)
        return self._broker

    def take_over(self, port: int, entry: dict, *, say: Callable[[str], None]) -> None:
        """Record the orphaned server on ``port`` as held by this process."""
        say(f"port {port}: adopted the orphaned server (pid {entry['pid']}) the process "
            f"that leased it (pid {entry['owner_pid']}) left behind; this process holds it "
            "now")
        self._mine[str(port)] = {**entry, "owner_pid": os.getpid()}
        self.save()

    def adopt(self, spec: ServerSpec) -> ServerInfo | None:
        """The running server for ``spec`` on its port, if the lease record holds one there.
        ``None`` for a port nothing answers on, and for one only an unmanaged server
        answers on."""
        base_url = f"http://{DEFAULT_HOST}:{spec.port}"
        if str(spec.port) not in self.load() or not is_healthy(base_url, timeout=1.0):
            return None
        if refuses_key(base_url):
            raise ServerFailed(f"port {spec.port}: the server there refuses this build's key, so it is not shared")

        mismatch = serving_mismatch(spec, reported_models(base_url), serving_params(base_url))
        entry = self.load().get(str(spec.port), {})
        if mismatch := admission.differences(spec, entry, mismatch):
            raise ServerFailed(
                f"port {spec.port} is already serving different settings -- "
                + "; ".join(mismatch)
                + ". Stop it, or lease on a different port."
            )

        logger.info("adopting the server already healthy on %s", base_url)
        return ServerInfo(
            base_url=base_url,
            port=spec.port,
            pid=self.recorded_pid(spec.port),
            backend=self.backend_for(spec).name,
            adopted=True,
        )

    def disown(self, info: ServerInfo) -> None:
        """Record the server under its own pid, held by nobody, and stop tracking it in this process."""
        self.children.detach(info.port)
        exit_guard.release(info.pid)
        entry = self._mine.pop(str(info.port), None)
        if entry is None or not info.pid:
            self.save()
            return
        with self._exclusive():
            state = merge_state(self.load(), self._mine, os.getpid())
            state[str(info.port)] = {**entry, "owner_pid": info.pid}
            self._write(state)

    # ------------------------------------------------------------------ state file

    def pending(self, spec: ServerSpec, *, lease: str = "", est_mb: int = 0, spare_mb: int = 0) -> Lease:
        """Write the server down before it exists, and hand the backend the proof.

        The record carries the port, the model, this process as owner with no pid yet and the node's lease of the memory and
        slot (``est_mb`` is the memory); `record` fills the pid in once the server answers, `forget` takes the entry out
        and gives the lease back if it never does. Between the two, a port that looks unrecorded is one this
        manager is starting on -- never one it may kill.
        """
        self._mine[str(spec.port)] = ledger.entry(spec, backend=self.backend_for(spec).name, lease=lease, est_mb=est_mb, extra={"spare_mb": spare_mb})
        self.save()
        return Lease(port=spec.port, owner_pid=os.getpid(), state_file=str(self.state_file),
                     stop_on_exit=self.stop_on_exit)

    def record(self, spec: ServerSpec, info: ServerInfo,
                iq: quant_guard.IqQuant | None = None, asked: ServerSpec | None = None) -> None:
        """Write down the server started with ``spec``. Where the lease ``asked`` for another draft head, that is
        kept beside it, so the same lease still finds this server."""
        swapped = asked is not None and (str(asked.draft or ""), asked.spec_type) != (str(spec.draft or ""), spec.spec_type)
        kept = kvcache.effective(spec)
        pending = self._mine.get(str(spec.port)) or {}
        drafting = not (spec.mtp is True and not info.mtp)  # a head the server refused is not one it runs with
        self._mine[str(spec.port)] = ledger.entry(
            spec, backend=info.backend, lease=pending.get("lease", ""), est_mb=pending.get("est_mb", 0), info=info,
            extra={"mtp": info.mtp, "cache_type_k": kept.k, "cache_type_v": kept.v, "kv_cache": kept.said,
                   "kv_notes": list(kept.notes), "draft": str(spec.draft or "") if drafting else "",
                   "spec_type": spec.spec_type if drafting else "",
                   "chat_template_file": str(spec.chat_template_file or ""), "mtp_note": info.mtp_note,
                   "spare_mb": pending.get("spare_mb", 0) if info.mmproj else 0,   # held for a projector only where one is loaded
                   **({"iq_warning": iq.name} if iq is not None else {}),
                   **({"asked": {"draft": str(asked.draft or ""), "spec_type": asked.spec_type,
                                 **({"mtp": Path(str(asked.draft or "embedded")).name} if asked.mtp else {})}}
                      if swapped else {})})
        forget_server(info.base_url)
        if info.process is not None:
            self.children.hold(info.port, info.process)
        self.save()
        self._bound(pending.get("lease", ""), info.pid)

    def forget(self, port: int, *, grace_s: float = 5.0) -> None:
        self.children.stop(port, grace_s=grace_s)
        serverkeys.forget(port)
        self.given_back(self._mine.pop(str(port), None))
        self.save()

    def unreserve(self, port: int) -> None:
        """Take back the pending record of a start that will not happen."""
        self._mine.pop(str(port), None)
        self.save()

    def started(self) -> list[dict]:
        """The records of the servers this process started that are still the processes they were written for."""
        return [entry for entry in list(self._mine.values()) if isinstance(entry.get("pid"), int) and same_process(entry)]

    def drop_all(self, *, grace_s: float = 5.0) -> None:
        """End what is left of this process's child servers and take every entry of its own off the records."""
        for entry in list(self._mine.values()):
            self.given_back(entry)
        self.children.stop_all(grace_s=grace_s)
        self._mine.clear()
        self.save()

    def register_unmanaged(self, port: int, seen: unmanaged.Examined) -> None:
        """Put the examined server on ``port`` in the registry as one poolhouse does not own."""
        with self._exclusive():
            state = merge_state(self.load(), self._mine, os.getpid())
            state[str(port)] = unmanaged.adopt_entry(port, seen)
            self._write(state)

    def _record_of(self, port: int, pid: int | None) -> dict | None:
        """The record naming ``pid`` as the server on ``port``: this manager's own entry, else the one on file."""
        found = (self._mine.get(str(port)), self.load().get(str(port)))
        return next((one for one in found if isinstance(one, dict) and one.get("pid") == pid), None)

    def proven(self, port: int, pid: int | None) -> int | None:
        """``pid`` while a record names it as the server on ``port`` and `ownership.same_process` holds for that record, else
        None: a stored number may be anybody's by now, so only a proven one is signalled."""
        record = self._record_of(port, pid)
        return pid if record and same_process(record) else None

    def drop_record(self, port: int, pid: int | None) -> None:
        """Take the record of ``port`` naming ``pid`` out of this manager and off the file, whoever wrote it. Nothing is signalled."""
        own = self._mine.get(str(port))
        if own is not None and own.get("pid") == pid:
            self.given_back(self._mine.pop(str(port)))
        self.given_back(ledger.forget(self.state_file, port, pid))

    def _bound(self, lease: str, pid: int | None) -> None:
        """Bind the node's lease of a server to the server's process, so the memory comes back when it ends."""
        if lease and pid:
            try:
                self.table.renew(lease, ttl_s=admission.KEEP_S, pid=pid)
            except (Refused, OSError) as why:
                logger.warning("the lease %s of the server (pid %s) was not bound to it: %s", lease, pid, why)

    def given_back(self, entry: dict | None) -> None:
        """Give the node the lease an entry of the registry holds; the node ends it with the server's process anyway."""
        if entry and entry.get("lease"):
            with contextlib.suppress(Refused, OSError):
                self.table.release(str(entry["lease"]))

    def load(self) -> dict:
        try:
            parsed = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _write(self, state: dict) -> None:
        write_json(self.state_file, state)

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Hold the state file against every other thread and process for the block."""
        with self._lock, only_one(self.state_file.with_suffix(".lock"), wait=True,
                                  timeout=ledger.STATE_LOCK_S, announce=logger.debug):
            yield

    def settle_exited(self) -> list[Exit]:
        """Wait on every server of ours that died on its own and take it off the record, so it
        is neither defunct nor still leased; returns each, once, for the caller to report."""
        self.children.sweep()
        gone = self.children.take_untold()
        for one in gone:
            exit_guard.release(one.pid)
            if (self._mine.get(str(one.port)) or {}).get("pid") == one.pid:
                self.forget(one.port)
        return gone

    def save(self) -> None:
        self.children.sweep()
        ledger.save(self.state_file, self._mine)

    def recorded_pid(self, port: int) -> int | None:
        entry = self.load().get(str(port))
        pid = entry.get("pid") if isinstance(entry, dict) else None
        return pid if isinstance(pid, int) else None

    def port_lock(self, port: int) -> threading.Lock:
        with self._lock:
            return self._port_locks.setdefault(port, threading.Lock())

    def reclaim(self, port: int) -> bool:
        """Free ``port`` if one of our servers is holding it. A record whose process is no longer the server it was written
        for is forgotten, and that process is left alone."""
        recorded = self.recorded_pid(port)
        if recorded and not self.proven(port, recorded):
            self.drop_record(port, recorded)
            recorded = None
        if recorded:
            inuse.stopped(port, recorded, "sentinel holds what it serves, or its port was reclaimed")
        return reclaim_port(port, recorded_pids=[recorded] if recorded else None)


_DEFAULT: ServerManager | None = None
_DEFAULT_LOCK = threading.Lock()


def default_manager() -> ServerManager:
    """The manager `serve` uses when it is not given one, built on first use."""
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = ServerManager()
        return _DEFAULT


def manager_for(binary: str = "", build: str = "") -> ServerManager:
    """A manager over the named binary or build, or over whichever one is current."""
    made = LlamaServerBackend(binary=binary or None, build=build or None) if (binary or build) else None
    return ServerManager(made, state_file=lease_file())


@contextmanager
def serve(
    model: str | Path,
    *,
    port: int | None = None,
    context: int = 0,
    timeout: float | None = None,
    manager: ServerManager | None = None,
    roam: bool = True,
    escalate: bool = False,
    anyway: bool = False,
    iq: str = "",
    on_event: Event | None = None,
    say: Callable[[str], None] | None = None,
    reason: str = "",
    adopt_only: bool = False,
    borrow: bool = False,
    **spec_kwargs: object,
) -> Iterator[ServerInfo]:
    """Run a server for the duration of the block, yielding its ``ServerInfo``.

    ``roam``, ``escalate``, ``anyway``, ``iq``, ``on_event``, ``say``, ``reason``, ``adopt_only`` and ``borrow`` go to
    :meth:`~poolhouse.serve.broker_leasing.Leasing.take` of ``manager``'s broker. The keyword ``keep=True`` (not a spec field) leaves a server this block started up when it
    ends, recorded under its own pid as `poolhouse serve up` leaves one, so the next caller takes it warm; `poolhouse serve down` ends it.
    """
    keep = bool(spec_kwargs.pop("keep", False))
    manager = manager or default_manager()
    spec = ServerSpec(
        model=model,
        port=port if port is not None else free_port(),
        context=context,
        **spec_kwargs,  # type: ignore[arg-type]
    )
    if "auto" in (str(spec.draft or "").lower(), str(spec.mmproj or "").lower()):
        resolved = resolve_spec(spec, manager=manager)
        spec = replace(spec, draft=resolved.spec.draft, mmproj=resolved.spec.mmproj,
                       spec_type=resolved.spec.spec_type)
        if say is not None:
            for note in resolved.notes:
                say(note)
    with manager.broker.leased(spec, keep=keep, timeout=timeout, roam=roam, escalate=escalate, anyway=anyway, iq=iq,
                               on_event=on_event, say=say, reason=reason, adopt_only=adopt_only,
                               borrow=borrow) as info:
        yield info
