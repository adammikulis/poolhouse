"""Leasing a server: start one, or adopt the one already running."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import psutil

from poolhouse import leasetable, serverkeys
from poolhouse.client import is_healthy, reported_models
from poolhouse.client.chat import forget_server
from poolhouse.client.health import refuses_key, serving_params
from poolhouse.files import write_json
from poolhouse.hub import free_memory, room as machine_room, uploads
from poolhouse.lazy import load
from poolhouse.limits import read as limits_read
from poolhouse.lock import only_one
from poolhouse.ownership import lease_file, recorded_servers, same_process
from poolhouse.serve import (
    admission,
    draftstart,
    engines,
    exit_guard,
    guarded,
    inuse,
    kvcache,
    ledger,
    llamacpp_provider,
    mtp,
    private,
    projector,
    provenance,
    quant_guard,
    stopping,
    unmanaged,
)
from poolhouse.serve.admitting import Admitting
from poolhouse.serve.backend import (
    Lease,
    LlamaServerBackend,
    ServerBackend,
    ServerFailed,
    ServerInfo,
    ServerSpec,
)
from poolhouse.serve.binary import BinaryNotFound
from poolhouse.serve.children import Children, Exit
from poolhouse.serve.escalation import (
    Escalating,
    plan_for,
    restore,
    save_live,
    slots_on,
    summarise,
)
from poolhouse.serve.events import Caller, Event, Growth, emit
from poolhouse.serve.fitted import fitted, reusing_installed
from poolhouse.serve.leases import merge_state, orphaned
from poolhouse.serve.matching import model_matches, serving_mismatch
from poolhouse.serve.mlx_tree import MlxTreeBackend
from poolhouse.serve.mlxref import is_mlx
from poolhouse.serve.ports import DEFAULT_HOST, free_port, port_is_free, reclaim_port
from poolhouse.serve.preflight import PreflightFailed
from poolhouse.serve.process import (
    kill_process_tree,
    measuring,
    pid_exists,
    self_or_ancestor,
)
from poolhouse.serve.projecting import Projecting
from poolhouse.serve.slotdump import default_slot_save_path
from poolhouse.serve.weights import resident_of, scaled_timeout, weight_of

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


UNAVAILABLE_COOLDOWN_S = 3.0

# How much of what is free a second model may take before it is judged not to fit. Below 1.0
# because a model needs its weights *and* room to work in, and a machine that fills itself
# exactly swaps instead of serving.
BESIDE_HEADROOM = 0.8


@dataclass(frozen=True)
class Starting:
    """How a lease may be satisfied: ``roam`` lets it be served on another port, ``escalate``
    lets a server with too few slots be grown, ``anyway`` starts it during a measurement,
    ``iq`` is the IQ-quantisation mode (``off``, ``warn``, ``block``), ``who`` names the asker,
    ``adopt_only`` takes a server already up and starts none, and the rest are the checks the start runs."""

    roam: bool = True
    check_flags: bool = True
    preflight: bool = True
    warmup_request: bool = True
    escalate: bool = False
    anyway: bool = False
    iq: str = ""
    who: str = ""
    adopt_only: bool = False

    def checks(self) -> dict[str, bool]:
        """The checks a start runs, as the keyword arguments a backend takes."""
        return {"check_flags": self.check_flags, "preflight": self.preflight,
                "warmup_request": self.warmup_request}


class ServerManager(Admitting, Projecting):
    """Leases model servers, one per (model, port), shared across this machine."""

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
        self._leases: dict[str, ServerInfo] = {}
        self._mine: dict[str, dict] = {}
        self.children = Children()
        self._lock = threading.Lock()
        self._port_locks: dict[int, threading.Lock] = {}
        self._unavailable_until: dict[int, float] = {}
        self._swept = False

    def backend_for(self, spec: ServerSpec) -> ServerBackend:
        """The backend that serves ``spec``: the engine it names, tree decoding for MLX
        weights, anything else this manager's own."""
        if engine := engines.named(spec.engine):
            return engine.sandboxing(self.backend.sandboxed)
        if is_mlx(spec.model):
            return self.tree
        return llamacpp_provider.for_model(self.backend, spec.model, self._format_backends)

    # ------------------------------------------------------------------ leasing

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
        """The broker every start, release and escalation goes through."""
        if self._broker is None:
            from poolhouse.serve.broker_wire import broker_for  # broker_wire imports this module

            self._broker = broker_for(self)
        return self._broker

    def lease(self, spec: ServerSpec, *, timeout: float | None = None,
              roam: bool = True, check_flags: bool = True, preflight: bool = True,
              warmup_request: bool = True, escalate: bool = False, anyway: bool = False,
              iq: str = "", on_event: Event | None = None,
              say: Callable[[str], None] | None = None, reason: str = "", adopt_only: bool = False) -> ServerInfo:
        """A healthy server for ``spec``, from the broker: one already up that fits, else a
        new one when the machine has the memory for it. The broker waits for memory and
        refuses with `AdmissionRefused` when none comes free. ``reason`` is why, in one line.

        ``on_event`` and ``say`` are called with a broker running in this process and not
        with the machine's broker. The rest of the arguments are those of
        :meth:`_start_server`.
        """
        spec, _fit = fitted(reusing_installed(spec))
        wanted = quant_guard.mode(iq or self.iq)
        if wanted == "block":
            quant_guard.enforce(spec.model, gpu_layers=spec.n_gpu_layers, asked=wanted)
        how = Starting(roam, check_flags, preflight, warmup_request, escalate, anyway, wanted, adopt_only=adopt_only)
        info = self.broker.start(spec, Caller(on_event=on_event, say=say or self.say,
                                              claim=provenance.asked(reason)),
                                 timeout=timeout, options=asdict(how))
        if info.lease:
            self._leases[info.lease] = info
        return info

    def _start_server(self, spec: ServerSpec, *, timeout: float | None = None,
                      how: Starting | None = None, on_event: Event | None = None,
                      say: Callable[[str], None] | None = None) -> ServerInfo:
        """A healthy server for ``spec``: the one on its port, else one already up elsewhere that
        serves it, else a new one. Called by the broker and by nothing else.

        A server on the port whose leasing process has gone is an orphan: one serving what
        was asked for is adopted, one serving something else is stopped. With ``how.roam``
        a busy port is served beside, on a free port, when the memory allows. With
        ``how.escalate`` a server with fewer slots than asked is grown rather than
        refused. ``timeout=None`` scales with the weights on disk. `Measuring` refuses a
        start while another process holds the bench's measuring lock, unless ``how.anyway``.
        ``say`` (else ``self.say``, else the log) is told of each decision.
        """
        how = how or Starting()
        roam, anyway = how.roam, how.anyway
        escalate = how.escalate and self.backend_for(spec).escalates
        told = say or self.say or logger.info
        spec = self._permitted(spec, escalate)
        iq = self._quant_guard(spec, how)
        spec, drafting = self._with_mtp(spec, escalate)
        if drafting.note:
            (told if drafting.worth_saying else logger.info)(f"port {spec.port}: {drafting.note}")
        resolved_timeout = (
            timeout if timeout is not None else scaled_timeout(weight_of(spec.model)))
        if how.adopt_only:
            return self._already_up(spec, on_event=on_event)

        self._sweep_orphans(spec.port, told)
        with self._port_lock(spec.port):
            entry = self._load().get(str(spec.port))
            # one that refuses this build's key and is still here is in use or not ours (`refused_keys`): never stopped as a stray
            stray = (entry if isinstance(entry, dict) and orphaned(entry)
                     and not refuses_key(f"http://{DEFAULT_HOST}:{spec.port}") else None)
            try:
                adopted = self.adopt(spec)
            except ServerFailed as why:
                if stray is not None and (used := inuse.why_in_use(spec.port, stray, self.state_file)):
                    told(f"port {spec.port}: the server there is left running: {used}")
                    stray = None
                if escalate:
                    running = self._slots_shortfall(spec)
                    if running is not None:
                        more = (max(1, int(spec.parallel or 1))
                                - max(1, int(running.parallel or 1)))
                        return self._escalate(
                            running, Growth(add_slots=more, timeout=resolved_timeout,
                                            anyway=anyway),
                            Caller(on_event=on_event, say=told))
                if stray is None:
                    if roam and (reused := self._reusable(spec, on_event=on_event)):
                        return reused
                    if not roam or not port_is_free(spec.port):
                        try:
                            elsewhere = (self._beside(spec, timeout=resolved_timeout,
                                                      on_event=on_event, anyway=anyway,
                                                      **how.checks())
                                         if roam else None)
                        except admission.AdmissionRefused as refused:
                            raise admission.AdmissionRefused(f"{refused}. The server up on port "
                                                             f"{spec.port} was not shared: {why}") from refused
                        if elsewhere is not None:
                            return elsewhere
                    raise
                self._stop_orphan(spec.port, stray, say=told, why=str(why))
            else:
                if adopted is not None:
                    if stray is not None:
                        self._take_over(spec.port, stray, say=told)
                    emit(on_event, "ready", port=spec.port, adopted=True)
                    return adopted
                if (stray is None and not port_is_free(spec.port)
                        and is_healthy(f"http://{DEFAULT_HOST}:{spec.port}", timeout=1.0)):
                    taken = self._unmanaged_on(spec, told)
                    if taken is not None:
                        emit(on_event, "ready", port=spec.port, adopted=True)
                        return taken
                    if roam and (reused := self._reusable(spec, on_event=on_event)):
                        return reused
                    elsewhere = (self._beside(spec, timeout=resolved_timeout,
                                              on_event=on_event, anyway=anyway, **how.checks())
                                 if roam else None)
                    if elsewhere is not None:
                        return elsewhere
                    raise ServerFailed(
                        f"port {spec.port} is served by a server poolhouse did not start. "
                        f"It is left alone; lease on a different port, or set "
                        f"{unmanaged.ENV}=auto to adopt servers that pass its checks.")

            if roam and (reused := self._reusable(spec, on_event=on_event)):
                return reused
            try:
                info, served = self._launch(spec, timeout=resolved_timeout, on_event=on_event,
                                            anyway=anyway, reuse=roam, **how.checks())
            except (Measuring, PreflightFailed, admission.AdmissionRefused, guarded.SentinelRefused):
                self._forget(spec.port)
                raise
            except ServerFailed:
                self._forget(spec.port)
                self._unavailable_until[spec.port] = time.monotonic() + UNAVAILABLE_COOLDOWN_S
                raise

            self._unavailable_until.pop(spec.port, None)
            if not info.mtp_note:
                info = replace(info, mtp_note=drafting.note)
            if not info.adopted:
                self._record(served, info, iq=iq, asked=spec)
            return info

    def _quant_guard(self, spec: ServerSpec, how: Starting) -> quant_guard.IqQuant | None:
        """The IQ quantisation ``spec`` is when it was warned about; `BlockedQuant` in strict
        mode. llama.cpp specs only. The mode is the lease's own, else this process's; a
        lease from the broker wire carries none."""
        selected = self.backend_for(spec)
        if selected is not self.backend and not isinstance(selected, llamacpp_provider.PrismBackend):
            return None
        return quant_guard.enforce(spec.model, gpu_layers=spec.n_gpu_layers,
                                   asked=how.iq,
                                   who=how.who)

    def _permitted(self, spec: ServerSpec, escalate: bool) -> ServerSpec:
        """``spec`` as it will be started, or `ServerFailed` when the port was just given up
        on or a limit on this machine refuses the lease."""
        spec = private.sealed(reusing_installed(spec))
        if spec.chat_template_file and self.backend_for(spec).renders_late_system:
            spec = replace(spec, chat_template_file=None)
        if escalate and not spec.private:   # escalating saves slots to disk, which a private server never does
            # llama.cpp's slot-save file carries the cache's stream count, and a restore
            # raises "n_stream mismatch" the moment that count differs from the file's --
            # which a change in slot count always does unless every stream is one shared
            # buffer throughout, slot count or no. A lease that may later escalate is
            # kv_unified from its first launch, not only from the relaunch.
            if not spec.slot_save_path:
                spec = replace(spec, slot_save_path=str(default_slot_save_path()))
            if not spec.kv_unified:
                spec = replace(spec, kv_unified=True)

        if why := guarded.blocked(spec.model):
            raise guarded.SentinelRefused(why)
        if left := self.cooling(spec.port):
            raise ServerFailed(
                f"port {spec.port} was marked unavailable {left:.1f}s ago; "
                "not retrying yet (negative cache)"
            )

        refused = self._over_limit(spec)
        if refused:
            raise ServerFailed(refused)
        return spec

    def cooling(self, port: int) -> float:
        """The seconds until a start on ``port`` is tried again after one failed there; 0 when it may be now."""
        return max(0.0, self._unavailable_until.get(port, 0.0) - time.monotonic())

    def _with_mtp(self, spec: ServerSpec, escalate: bool) -> tuple[ServerSpec, mtp.Plan]:
        """``spec`` with the MTP head it is served with by default, and the plan that chose it.

        A head the default picked is verified against sentinel's pin like the weights; one
        that fails is left out and the lease goes on without it.
        """
        if self.backend_for(spec).drafts_itself:
            return spec, mtp.Plan()
        try:
            binary = self.backend_for(spec).binary  # type: ignore[attr-defined]
        except (BinaryNotFound, OSError, AttributeError):
            binary = None
        chosen = mtp.plan(spec, binary=binary, escalate=escalate)
        if chosen.draft:
            try:
                guarded.verify(chosen.draft, state_file=self.state_file, stop=self.reclaim)
            except guarded.SentinelRefused as refused:
                chosen = mtp.Plan(note=f"MTP off: {refused}", loud=True)
        return mtp.applied(spec, chosen), chosen

    def _launch(self, spec: ServerSpec, *, timeout: float, on_event: Event | None = None,
                anyway: bool = False, reuse: bool = False, **starting: Any) -> tuple[ServerInfo, ServerSpec]:
        """Start ``spec``, telling ``on_event`` when the load begins and ends. Answers the server and the spec it
        started with, which names another draft head, or none, where the one asked for would not do (`draftstart`).

        The one place a fresh process is asked for, so ``up``, an adopt that falls
        through to a real start, and :meth:`escalate`'s relaunch all say the same thing
        the same way. Refused with `Measuring` while somebody else measures this card,
        unless ``anyway``.
        """
        held = None if anyway else measurement_on_the_card()
        if held is not None:
            raise Measuring(
                f"port {spec.port}: the card is being measured by "
                f"{measurement_said(held)}. Loading a second model onto it would spoil "
                f"that measurement and this one. Wait for it to finish, stop it with "
                f"'python -m poolhouse.bench stop', or pass --anyway to load beside it.")
        asked, spare = spec, starting.pop("spare", False)
        spec, picked = self._projected(spec)
        def verify(part: object) -> None:
            guarded.verify(part, state_file=self.state_file, stop=self.reclaim)

        for part in guarded.parts_of(spec):
            if part:
                verify(part)
        emit(on_event, "loading", port=spec.port, model=Path(str(spec.model)).name,
              slots=max(1, int(spec.parallel or 1)))
        start = draftstart.Start(spec, self.backend_for(spec), verify=verify, say=self.say or logger.warning)
        admitted = self._admitted(start.first.spec, on_event=on_event, reuse=reuse, load_s=timeout,
                                  asked=projector.counted_as(asked, projector.Chosen(spec, picked), spare),
                                  shared=projector.counted_as(asked, projector.Chosen(start.first.spec, picked), spare))
        if isinstance(admitted, ServerInfo):
            return admitted, spec
        try:
            info, served = start.run(lambda backend, tried: self._started(backend, tried, admitted, picked, timeout=timeout, **starting))
        except projector.Fetched as got:   # chosen, verified and admitted again with the model's file, as any model on this machine
            self._forget(spec.port)
            return self._launch(replace(asked, model=got.model), timeout=timeout, on_event=on_event, anyway=anyway, reuse=reuse, spare=spare, **starting)
        emit(on_event, "ready", port=served.port, load_s=info.load_s, warmup_s=info.warmup_s)
        uploads.serving(served.model, served.draft or "", say=self.say or logger.warning)
        return info, served

    def _slots_shortfall(self, spec: ServerSpec) -> ServerSpec | None:
        """The settings actually running on ``spec.port``, if the only way they disagree with
        ``spec`` is holding fewer slots than asked. ``None`` for any other disagreement,
        another engine among them, or for nothing answering at all -- an escalation is a
        repair for one specific mismatch, not a second way to adopt."""
        base_url = f"http://{DEFAULT_HOST}:{spec.port}"
        other = admission.engine_difference(spec.engine, self._load().get(str(spec.port)) or {})
        if other or projector.unlike(spec, self._load().get(str(spec.port)) or {}) or not is_healthy(base_url, timeout=1.0):
            return None   # a server somebody holds is never relaunched to add or take away its pictures
        models = reported_models(base_url)
        params = serving_params(base_url)
        loaded_file = params.model if params else None
        if models and not any(model_matches(m, spec.model, loaded_file=loaded_file) for m in models):
            return None
        if params is None or params.total_slots is None or params.n_ctx is None:
            return None
        wanted_slots = max(int(spec.parallel or 1), 1)
        if params.total_slots >= wanted_slots:
            return None
        per_slot = int(spec.context) // wanted_slots
        if params.n_ctx < per_slot:
            return None
        return replace(spec, parallel=params.total_slots,
                       context=params.n_ctx * params.total_slots)

    def _sweep_orphans(self, keep: int, say: Callable[[str], None]) -> None:
        """Once per manager, stop every server on this machine whose leasing process has gone,
        except the one on ``keep``, which the lease about to run adopts or replaces. Only a
        record that proves its pid still belongs to the server (start time and command
        line) is acted on."""
        with self._lock:
            if self._swept:
                return
            self._swept = True
        for port, entry in recorded_servers(self.state_file).items():
            if port != keep and orphaned(entry, strict=True):
                with self._port_lock(port):
                    self._stop_orphan(port, entry, say=say, why="swept before a new start")

    def _stop_orphan(self, port: int, entry: dict, *, say: Callable[[str], None],
                     why: str) -> None:
        """Stop the orphaned server recorded on ``port`` and drop its record; one still in use is left running."""
        if used := inuse.why_in_use(port, entry, self.state_file):
            say(f"port {port}: the server (pid {entry['pid']}) whose leasing process has gone is left running: {used}")
            return
        say(f"port {port}: stopping the orphaned server (pid {entry['pid']}) the process "
            f"that leased it (pid {entry['owner_pid']}) left behind -- {why}")
        inuse.stopped(port, entry["pid"], f"nothing uses it and pid {entry['owner_pid']}, which leased it, has gone: {why}")
        kill_process_tree(int(entry["pid"]))
        self._save()

    def _take_over(self, port: int, entry: dict, *, say: Callable[[str], None]) -> None:
        """Record the orphaned server on ``port`` as held by this process."""
        say(f"port {port}: adopted the orphaned server (pid {entry['pid']}) the process "
            f"that leased it (pid {entry['owner_pid']}) left behind; this process holds it "
            "now")
        self._mine[str(port)] = {**entry, "owner_pid": os.getpid()}
        self._save()

    def _beside(self, spec: ServerSpec, *, timeout: float, on_event: Event | None = None,
                anyway: bool = False, **starting: Any) -> ServerInfo | None:
        """Serve it next to whatever holds the port, when there is room. None when there is not.

        Room is judged against the weights a server holds: a model is roughly its file size in
        memory less any gathered table it pages, and a machine that cannot hold one more should
        say so rather than start a load that will be killed halfway or swap the other server to
        a crawl.
        """
        room = free_memory()
        wanted = resident_of(spec.model)
        if room is not None and wanted and wanted > room * BESIDE_HEADROOM:
            return None
        moved = replace(spec, port=free_port())
        with self._port_lock(moved.port):
            try:
                info, served = self._launch(moved, timeout=timeout, on_event=on_event,
                                            anyway=anyway, reuse=True, **starting)
            except (Measuring, PreflightFailed, admission.AdmissionRefused, guarded.SentinelRefused):
                self._forget(moved.port)
                raise
            except ServerFailed:
                self._forget(moved.port)
                return None
            if not info.adopted:
                self._record(served, info, asked=moved)
            return info

    def adopt(self, spec: ServerSpec) -> ServerInfo | None:
        """The running server for ``spec`` on its port, if the lease record holds one there.
        ``None`` for a port nothing answers on, and for one only an unmanaged server
        answers on."""
        base_url = f"http://{DEFAULT_HOST}:{spec.port}"
        if str(spec.port) not in self._load() or not is_healthy(base_url, timeout=1.0):
            return None
        if refuses_key(base_url):
            raise ServerFailed(f"port {spec.port}: the server there refuses this build's key, so it is not shared")

        mismatch = serving_mismatch(spec, reported_models(base_url), serving_params(base_url))
        entry = self._load().get(str(spec.port), {})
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
            pid=self._recorded_pid(spec.port),
            backend=self.backend_for(spec).name,
            adopted=True,
        )

    def escalate(self, spec: ServerSpec, *, add_slots: int = 1, room: int | None = None,
                timeout: float | None = None, anyway: bool = False,
                on_event: Event | None = None,
                say: Callable[[str], None] | None = None) -> ServerInfo:
        """:meth:`_escalate`, asked of the broker."""
        return self.broker.escalate(spec, Growth(add_slots, room, timeout, anyway),
                                    Caller(on_event=on_event, say=say or self.say))

    def _escalate(self, spec: ServerSpec, growth: Growth, caller: Caller) -> ServerInfo:
        """Grow the server on ``spec.port`` by ``growth.add_slots`` conversations, keeping
        every one already live.

        ``spec`` is the settings the port is serving now. Each live slot is saved through
        ``/slots/{id}?action=save`` first. The cache grows when ``fit`` says the room is
        there, else the existing total is split across more slots, and a conversation too
        long for its share is summarised and re-seeded. Raises `EscalationRefused` when a
        live conversation would be dropped and summarising it did not rescue that.
        """
        add_slots, room, timeout, anyway = (growth.add_slots, growth.room, growth.timeout,
                                            growth.anyway)
        on_event, say = caller.on_event, caller.say
        told = say or self.say or logger.info
        current_slots = max(1, int(spec.parallel or 1))
        new_slots = current_slots + max(1, int(add_slots))
        per_slot = max(1, int(spec.context) // current_slots)
        run = Escalating(f"http://{DEFAULT_HOST}:{spec.port}", spec.port,
                         timeout=timeout, on_event=on_event)

        if not is_healthy(run.base_url, timeout=2.0):
            raise ServerFailed(f"nothing is answering on port {spec.port} to escalate")
        if not spec.slot_save_path:
            raise ServerFailed(
                f"port {spec.port} was not started with --slot-save-path; its live "
                "conversations cannot be saved before a relaunch"
            )

        live, prompts = slots_on(run)
        spec = projector.kept(spec, entry := self._load().get(str(spec.port)) or {})
        room_bytes = (int(room) if room is not None else machine_room()) - projector.held_bytes(spec.mmproj)
        plan = plan_for(spec, new_slots=new_slots, per_slot=per_slot, live=live,
                        room_bytes=room_bytes)

        emit(on_event, "escalating", port=spec.port, mode=plan.mode, reason=plan.reason,
             from_slots=current_slots, to_slots=new_slots)
        told(f"port {spec.port}: escalating from {current_slots} to {new_slots} slot(s) "
            f"by {plan.mode} -- {plan.reason}")

        saved = save_live(run, live)
        summaries = summarise(run, plan.too_long, prompts=prompts, saved=saved)

        pid = self._recorded_pid(spec.port)
        emit(on_event, "stopping", port=spec.port, pid=pid)
        inuse.stopped(spec.port, pid, f"relaunched with {new_slots} slot(s), its live conversations saved first", asker=caller.label)
        stopping.stop_server(self.children, spec.port, self._proven(spec.port, pid))
        self._forget(spec.port)

        # kv_unified keeps the cache's stream count at 1 across the relaunch; any other
        # value makes a save from the old slot count unrestorable into the new one,
        # "n_stream mismatch" thrown by llama.cpp's own state reader whichever slot it is.
        new_spec = replace(spec, parallel=new_slots, context=plan.new_context,
                           kv_unified=True)
        resolved_timeout = (
            timeout if timeout is not None else scaled_timeout(weight_of(spec.model)))
        info, served = self._launch(new_spec, timeout=resolved_timeout, on_event=on_event,
                                    anyway=anyway, spare=bool(entry.get("spare_mb")))
        # recorded now, not after every restore: a restore failure below must not leave a
        # live, healthy process this manager has forgotten it started
        self._record(served, info, asked=new_spec)

        restore(replace(run, base_url=info.base_url), live, summaries=summaries,
                saved=saved)

        emit(on_event, "done", port=spec.port, slots=new_slots, mode=plan.mode)
        told(f"port {spec.port}: now serving {new_slots} slot(s)")
        return info

    def release(self, info: ServerInfo, *, grace_s: float = 5.0) -> None:
        """Let go of a lease; the broker stops the server when nobody else holds it. A
        record with no lease is stopped directly."""
        if info.lease:
            self._leases.pop(info.lease, None)
            self.broker.drop(info, grace_s=grace_s)
            return
        self._stop_server(info, grace_s=grace_s)

    def _stop_server(self, info: ServerInfo, *, grace_s: float = 5.0, why: str = "its owner let it go") -> None:
        """Stop a server this process started. Adopted servers are left running. ``why`` empty: the caller has recorded the stop."""
        if info.adopted:
            logger.debug("not stopping %s: we adopted it", info.base_url)
            return
        if why:
            inuse.stopped(info.port, info.pid, why)
        stopping.stop_server(self.children, info.port, self._proven(info.port, info.pid), proc=info.process, grace_s=grace_s)
        self._forget(info.port)
        if info.pid and not self._proven(info.port, info.pid):   # ended, or never that process
            self.drop_record(info.port, info.pid)

    def detach(self, info: ServerInfo) -> None:
        """Record the server under its own pid, held by nobody, until it is taken down."""
        self.broker.detach(info)

    def _detach(self, info: ServerInfo) -> None:
        """Record the server under its own pid and stop tracking it in this process."""
        self.children.detach(info.port)
        exit_guard.release(info.pid)
        entry = self._mine.pop(str(info.port), None)
        if entry is None or not info.pid:
            self._save()
            return
        with self._exclusive():
            state = merge_state(self._load(), self._mine, os.getpid())
            state[str(info.port)] = {**entry, "owner_pid": info.pid}
            self._write(state)

    def stop_all(self, *, grace_s: float = 5.0) -> list[int]:
        """Release every lease this process holds and stop every server it started."""
        stopped: list[int] = []
        for info in list(self._leases.values()):
            self.release(info, grace_s=grace_s)
            if info.pid:
                stopped.append(info.pid)
        for entry in list(self._mine.values()):
            pid = entry.get("pid")
            if isinstance(pid, int) and same_process(entry):
                inuse.stopped(int(entry.get("port") or 0), pid, "the manager that started it is closing")
                stopped += [one.pid for one in stopping.stop_server(self.children, int(entry.get("port") or 0), pid,
                                                                 grace_s=grace_s)]
            self._given_back(entry)
        self.children.stop_all(grace_s=grace_s)
        self._mine.clear()
        self._save()
        return stopped

    def close(self) -> None:
        """Stop every server this manager started. Servers it adopted are left running."""
        self.stop_all()

    def __enter__(self) -> ServerManager:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ state file

    def _pending(self, spec: ServerSpec, *, lease: str = "", est_mb: int = 0, spare_mb: int = 0) -> Lease:
        """Write the server down before it exists, and hand the backend the proof.

        The record carries the port, the model, this process as owner with no pid yet and the node's lease of the memory and
        slot (``est_mb`` is the memory); `_record` fills the pid in once the server answers, `_forget` takes the entry out
        and gives the lease back if it never does. Between the two, a port that looks unrecorded is one this
        manager is starting on -- never one it may kill.
        """
        self._mine[str(spec.port)] = ledger.entry(spec, backend=self.backend_for(spec).name, lease=lease, est_mb=est_mb, extra={"spare_mb": spare_mb})
        self._save()
        return Lease(port=spec.port, owner_pid=os.getpid(), state_file=str(self.state_file),
                     stop_on_exit=self.stop_on_exit)

    def _record(self, spec: ServerSpec, info: ServerInfo,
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
        self._save()
        self._bound(pending.get("lease", ""), info.pid)

    def _forget(self, port: int, *, grace_s: float = 5.0) -> None:
        self.children.stop(port, grace_s=grace_s)
        serverkeys.forget(port)
        self._given_back(self._mine.pop(str(port), None))
        self._save()

    def _load(self) -> dict:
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
                self._forget(one.port)
        return gone

    def _save(self) -> None:
        self.children.sweep()
        ledger.save(self.state_file, self._mine)

    def _recorded_pid(self, port: int) -> int | None:
        entry = self._load().get(str(port))
        pid = entry.get("pid") if isinstance(entry, dict) else None
        return pid if isinstance(pid, int) else None

    def _port_lock(self, port: int) -> threading.Lock:
        with self._lock:
            return self._port_locks.setdefault(port, threading.Lock())

    def _over_limit(self, spec: ServerSpec) -> str:
        """Why this machine's limits refuse this lease, or "". A server already up on this
        port is adopted rather than added, so it is not counted against the server limit."""
        limits = limits_read()
        if not (limits.servers or limits.slots):
            return ""
        running = sum(1 for port, entry in recorded_servers(self.state_file).items()
                      if port != spec.port and pid_exists(int(entry.get("pid") or 0)))
        return limits.refusal(running=running, slots=max(1, int(spec.parallel or 1)))

    def reclaim(self, port: int) -> bool:
        """Free ``port`` if one of our servers is holding it. A record whose process is no longer the server it was written
        for is forgotten, and that process is left alone."""
        recorded = self._recorded_pid(port)
        if recorded and not self._proven(port, recorded):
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
    **spec_kwargs: object,
) -> Iterator[ServerInfo]:
    """Run a server for the duration of the block, yielding its ``ServerInfo``.

    ``roam``, ``escalate``, ``anyway``, ``iq``, ``on_event``, ``say``, ``reason`` and ``adopt_only`` go to
    :meth:`ServerManager.lease`. The keyword ``keep=True`` (not a spec field) leaves a server this block started up when it
    ends, recorded under its own pid as `poolhouse-serve up` leaves one, so the next caller takes it warm; `poolhouse-serve down` ends it.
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
        # `ops` imports this module, so it loads on first use; it is what `poolhouse-serve up` asks.
        resolved = load("poolhouse.serve.ops").resolve_spec(spec, manager=manager)
        spec = replace(spec, draft=resolved.spec.draft, mmproj=resolved.spec.mmproj,
                       spec_type=resolved.spec.spec_type)
        if say is not None:
            for note in resolved.notes:
                say(note)
    info = manager.lease(spec, timeout=timeout, roam=roam, escalate=escalate,
                         anyway=anyway, iq=iq, on_event=on_event, say=say, reason=reason, adopt_only=adopt_only)
    try:
        yield info
    finally:
        if keep and not info.adopted:
            manager.detach(info)
        else:
            manager.release(info)


def stop_all_servers() -> list[int]:
    """Stop every model server recorded on this machine by any live owner."""
    stopped: list[int] = []
    held = lease_file()
    try:
        state = json.loads(held.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return stopped

    kept = {}
    for key, entry in state.items() if isinstance(state, dict) else []:
        if not isinstance(entry, dict):
            continue
        if entry.get("unmanaged"):
            kept[key] = entry
            continue
        pid = entry.get("pid")
        if isinstance(pid, int) and same_process(entry):
            inuse.stopped(int(entry.get("port") or key), pid, "every recorded server was asked to stop")
            stopped += kill_process_tree(pid)

    if kept:
        write_json(held, kept)
    else:
        held.unlink(missing_ok=True)
    return stopped
