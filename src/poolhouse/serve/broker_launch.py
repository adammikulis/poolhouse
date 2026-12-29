"""The broker's start of a model server: what a lease asks of it (`Starting`), and the `Launcher` that adopts, shares, starts beside,
grows and stops what is in the way for one manager's records and backends. Only a broker builds one, and it starts servers only inside
`grant.broker_grant`.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from poolhouse import procscan
from poolhouse.client import is_healthy, reported_models
from poolhouse.client.health import refuses_key, serving_params
from poolhouse.hub import free_memory, room as machine_room, uploads
from poolhouse.limits import read as limits_read
from poolhouse.lock import only_one
from poolhouse.ownership import recorded_servers
from poolhouse.serve import (
    admission,
    draftstart,
    guarded,
    inuse,
    ledger,
    llamacpp_provider,
    mtp,
    private,
    projector,
    quant_guard,
    stopping,
    unmanaged,
)
from poolhouse.serve.admitting import Admitting
from poolhouse.serve.backend import ServerFailed, ServerInfo, ServerSpec
from poolhouse.serve.binary import BinaryNotFound
from poolhouse.serve.escalation import Escalating, plan_for, restore, save_live, slots_on, summarise
from poolhouse.serve.events import Caller, Event, Growth, emit
from poolhouse.serve.fitted import reusing_installed
from poolhouse.serve.leases import orphaned
from poolhouse.serve.manager import (
    Measuring,
    ServerManager,
    measurement_on_the_card,
    measurement_said,
)
from poolhouse.serve.matching import model_matches
from poolhouse.serve.ports import DEFAULT_HOST, free_port, port_is_free
from poolhouse.serve.preflight import PreflightFailed
from poolhouse.serve.process import kill_process_tree
from poolhouse.serve.projecting import Projecting
from poolhouse.serve.slotdump import default_slot_save_path
from poolhouse.serve.weights import resident_of, scaled_timeout, weight_of

__all__ = ["BESIDE_HEADROOM", "UNAVAILABLE_COOLDOWN_S", "Launcher", "Starting"]

logger = logging.getLogger(__name__)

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
    ``adopt_only`` takes a server already up and starts none, ``borrow`` makes letting the lease go stop nothing (for one who uses
    a server that is not theirs to end), and the rest are the checks the start runs."""

    roam: bool = True
    check_flags: bool = True
    preflight: bool = True
    warmup_request: bool = True
    escalate: bool = False
    anyway: bool = False
    iq: str = ""
    who: str = ""
    adopt_only: bool = False
    borrow: bool = False

    def checks(self) -> dict[str, bool]:
        """The checks a start runs, as the keyword arguments a backend takes."""
        return {"check_flags": self.check_flags, "preflight": self.preflight,
                "warmup_request": self.warmup_request}


class Launcher(Admitting, Projecting):
    """The starts and growths of one manager's servers: its records and backends, and what this broker knows of starting on its ports."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self._unavailable_until: dict[int, float] = {}
        self._swept = False
        self._swept_lock = threading.Lock()

    def start(self, spec: ServerSpec, *, timeout: float | None = None,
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
        ``say`` (else ``self.manager.say``, else the log) is told of each decision.
        """
        how = how or Starting()
        roam, anyway = how.roam, how.anyway
        escalate = how.escalate and self.manager.backend_for(spec).escalates
        told = say or self.manager.say or logger.info
        spec = self._permitted(spec, escalate)
        iq = self._quant_guard(spec, how)
        spec, drafting = self._with_mtp(spec, escalate)
        if drafting.note:
            (told if drafting.worth_saying else logger.info)(f"port {spec.port}: {drafting.note}")
        resolved_timeout = (
            timeout if timeout is not None else scaled_timeout(weight_of(spec.model)))
        if how.adopt_only:
            return self._already_up(spec, on_event=on_event, roam=how.roam)

        self._sweep_orphans(spec.port, told)
        with self.manager.port_lock(spec.port):
            entry = self.manager.load().get(str(spec.port))
            # one that refuses this build's key and is still here is in use or not ours (`refused_keys`): never stopped as a stray
            stray = (entry if isinstance(entry, dict) and orphaned(entry)
                     and not refuses_key(f"http://{DEFAULT_HOST}:{spec.port}") else None)
            try:
                adopted = self.manager.adopt(spec)
            except ServerFailed as why:
                if stray is not None and (used := inuse.why_in_use(spec.port, stray, self.manager.state_file)):
                    told(f"port {spec.port}: the server there is left running: {used}")
                    stray = None
                if escalate:
                    running = self._slots_shortfall(spec)
                    if running is not None:
                        more = (max(1, int(spec.parallel or 1))
                                - max(1, int(running.parallel or 1)))
                        return self.escalate(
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
                        self.manager.take_over(spec.port, stray, say=told)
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
                self.manager.forget(spec.port)
                raise
            except ServerFailed:
                self.manager.forget(spec.port)
                self._unavailable_until[spec.port] = time.monotonic() + UNAVAILABLE_COOLDOWN_S
                raise

            self._unavailable_until.pop(spec.port, None)
            if not info.mtp_note:
                info = replace(info, mtp_note=drafting.note)
            if not info.adopted:
                self.manager.record(served, info, iq=iq, asked=spec)
            return info

    def _quant_guard(self, spec: ServerSpec, how: Starting) -> quant_guard.IqQuant | None:
        """The IQ quantisation ``spec`` is when it was warned about; `BlockedQuant` in strict
        mode. llama.cpp specs only. The mode is the lease's own, else this process's; a
        lease from the broker wire carries none."""
        selected = self.manager.backend_for(spec)
        if selected is not self.manager.backend and not isinstance(selected, llamacpp_provider.PrismBackend):
            return None
        return quant_guard.enforce(spec.model, gpu_layers=spec.n_gpu_layers,
                                   asked=how.iq,
                                   who=how.who)

    def _permitted(self, spec: ServerSpec, escalate: bool) -> ServerSpec:
        """``spec`` as it will be started, or `ServerFailed` when the port was just given up
        on or a limit on this machine refuses the lease."""
        spec = private.sealed(reusing_installed(spec))
        if spec.chat_template_file and self.manager.backend_for(spec).renders_late_system:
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
        if self.manager.backend_for(spec).drafts_itself:
            return spec, mtp.Plan()
        try:
            binary = self.manager.backend_for(spec).binary  # type: ignore[attr-defined]
        except (BinaryNotFound, OSError, AttributeError):
            binary = None
        chosen = mtp.plan(spec, binary=binary, escalate=escalate)
        if chosen.draft:
            try:
                guarded.verify(chosen.draft, state_file=self.manager.state_file, stop=self.manager.reclaim)
            except guarded.SentinelRefused as refused:
                chosen = mtp.Plan(note=f"MTP off: {refused}", loud=True)
        return mtp.applied(spec, chosen), chosen

    def _launched(self, spec: ServerSpec, *, timeout: float, given: projector.Asked, on_event: Event | None = None,  # noqa: PLR0913 - `_launch` adds `given`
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
        def verify(part: object) -> None:
            guarded.verify(part, state_file=self.manager.state_file, stop=self.manager.reclaim)

        for part in guarded.parts_of(spec):
            if part:
                verify(part)
        emit(on_event, "loading", port=spec.port, model=Path(str(spec.model)).name, slots=max(1, int(spec.parallel or 1)))
        start = draftstart.Start(spec, self.manager.backend_for(spec), verify=verify, say=self.manager.say or logger.warning)
        admitted = self._admitted(start.first.spec, on_event=on_event, reuse=reuse, load_s=timeout,
                                  **self._counted(given, spec, start.first.spec))
        if isinstance(admitted, ServerInfo):
            return admitted, spec
        info, served = start.run(lambda backend, tried: self._started(backend, tried, admitted, given.picked, timeout=timeout, **starting))
        emit(on_event, "ready", port=served.port, load_s=info.load_s, warmup_s=info.warmup_s)
        uploads.serving(served.model, served.draft or "", say=self.manager.say or logger.warning)
        return info, served

    def _slots_shortfall(self, spec: ServerSpec) -> ServerSpec | None:
        """The settings actually running on ``spec.port``, if the only way they disagree with
        ``spec`` is holding fewer slots than asked. ``None`` for any other disagreement,
        another engine among them, or for nothing answering at all -- an escalation is a
        repair for one specific mismatch, not a second way to adopt."""
        base_url = f"http://{DEFAULT_HOST}:{spec.port}"
        if self._differs(spec) or not is_healthy(base_url, timeout=1.0):
            return None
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
        with self._swept_lock:
            if self._swept:
                return
            self._swept = True
        for port, entry in recorded_servers(self.manager.state_file).items():
            if port != keep and orphaned(entry, strict=True):
                with self.manager.port_lock(port):
                    self._stop_orphan(port, entry, say=say, why="swept before a new start")

    def _stop_orphan(self, port: int, entry: dict, *, say: Callable[[str], None],
                     why: str) -> None:
        """Stop the orphaned server recorded on ``port`` and drop its record; one still in use is left running."""
        if used := inuse.why_in_use(port, entry, self.manager.state_file):
            say(f"port {port}: the server (pid {entry['pid']}) whose leasing process has gone is left running: {used}")
            return
        say(f"port {port}: stopping the orphaned server (pid {entry['pid']}) the process "
            f"that leased it (pid {entry['owner_pid']}) left behind -- {why}")
        inuse.stopped(port, entry["pid"], f"nothing uses it and pid {entry['owner_pid']}, which leased it, has gone: {why}")
        kill_process_tree(int(entry["pid"]))
        self.manager.save()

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
        with self.manager.port_lock(moved.port):
            try:
                info, served = self._launch(moved, timeout=timeout, on_event=on_event,
                                            anyway=anyway, reuse=True, **starting)
            except (Measuring, PreflightFailed, admission.AdmissionRefused, guarded.SentinelRefused):
                self.manager.forget(moved.port)
                raise
            except ServerFailed:
                self.manager.forget(moved.port)
                return None
            if not info.adopted:
                self.manager.record(served, info, asked=moved)
            return info

    def escalate(self, spec: ServerSpec, growth: Growth, caller: Caller) -> ServerInfo:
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
        told = say or self.manager.say or logger.info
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
        spec = projector.kept(spec, entry := self.manager.load().get(str(spec.port)) or {})
        room_bytes = (int(room) if room is not None else machine_room()) - projector.held_bytes(spec.mmproj)
        plan = plan_for(spec, new_slots=new_slots, per_slot=per_slot, live=live,
                        room_bytes=room_bytes)

        emit(on_event, "escalating", port=spec.port, mode=plan.mode, reason=plan.reason,
             from_slots=current_slots, to_slots=new_slots)
        told(f"port {spec.port}: escalating from {current_slots} to {new_slots} slot(s) "
            f"by {plan.mode} -- {plan.reason}")

        saved = save_live(run, live)
        summaries = summarise(run, plan.too_long, prompts=prompts, saved=saved)

        # a holder of this server judges it by its record, which names a stopped process or none until the new one is written
        with only_one(ledger.relaunch_lock(self.manager.state_file, spec.port), announce=logger.debug):
            pid = self.manager.recorded_pid(spec.port)
            emit(on_event, "stopping", port=spec.port, pid=pid)
            inuse.stopped(spec.port, pid, f"relaunched with {new_slots} slot(s), its live conversations saved first", asker=caller.label)
            stopping.stop_server(self.manager.children, spec.port, self.manager.proven(spec.port, pid))
            self.manager.forget(spec.port)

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
            self.manager.record(served, info, asked=new_spec)

        restore(replace(run, base_url=info.base_url), live, summaries=summaries,
                saved=saved)

        emit(on_event, "done", port=spec.port, slots=new_slots, mode=plan.mode)
        told(f"port {spec.port}: now serving {new_slots} slot(s)")
        return info

    def _over_limit(self, spec: ServerSpec) -> str:
        """Why this machine's limits refuse this lease, or "". A server already up on this
        port is adopted rather than added, so it is not counted against the server limit."""
        limits = limits_read()
        if not (limits.servers or limits.slots):
            return ""
        running = sum(1 for port, entry in recorded_servers(self.manager.state_file).items()
                      if port != spec.port and procscan.alive(int(entry.get("pid") or 0)))
        return limits.refusal(running=running, slots=max(1, int(spec.parallel or 1)))
