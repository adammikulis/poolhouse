"""What ``poolhouse-serve`` does, as functions that take values and return them.

One per subcommand -- `status`, `processes`, `up`, `preflight`, `servings`, `fit_markdown`,
`tensors`, `measure`, `memory`, `limits`, `reclaim`, `down`, `orphans`, `escalate` --
with the helpers they share. `poolhouse.serve.cli` parses and prints; nothing here does
either. `Refused` carries the lines a command says when it will not act.
"""

from __future__ import annotations

import os
import platform
import struct
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from poolhouse import caller, home, hub, limits as limits_mod
from poolhouse.client import is_healthy, reported_models
from poolhouse.client.counters import Speculative, read_speculative
from poolhouse.client.health import serving_params
from poolhouse.fleet.serving import Serving
from poolhouse.hub import naming
from poolhouse.log import warn
from poolhouse.ownership import lease_file, recorded_servers, same_process
from poolhouse.serve import (
    admission,
    broker_wire,
    chat_template as chat_template_mod,
    engines,
    fit as fit_mod,
    inuse,
    kvcache,
    measuring as measuring_mod,
    preflight as preflight_mod,
    profile as profile_mod,
    projector,
    reclaim as reclaim_mod,
    stopping,
    tablestate,
    tensors as tensors_mod,
)
from poolhouse.serve.backend import (
    LlamaServerBackend,
    ServerFailed,
    ServerInfo,
    ServerSpec,
)
from poolhouse.serve.binary import BinaryNotFound
from poolhouse.serve.broker import Broker
from poolhouse.serve.children import Children
from poolhouse.serve.fitted import fitted
from poolhouse.serve.leases import orphaned
from poolhouse.serve.manager import ServerManager
from poolhouse.serve.mlx_tree import report_for
from poolhouse.serve.mlxref import is_mlx
from poolhouse.serve.ports import DEFAULT_HOST, server_pids_on_port
from poolhouse.serve.process import every_server, machine_memory, pid_exists
from poolhouse.serve.slotdump import default_slot_save_path
from poolhouse.units import human_bytes, parse_duration

__all__ = ["FIT_HEAD", "PROBE_TIMEOUT", "Drafting", "Left", "Limits",
           "Machine",
           "Processes", "Recorded", "Refused", "Resolved", "Snapshot", "Started",
           "Status", "Stopped", "alongside", "announce", "base_url_for", "beacon",
           "cache_of", "down", "drafted", "escalate", "fit_markdown", "fit_page", "judge",
           "limits", "look", "manager_for", "measure", "memory", "orphans", "preflight",
           "processes", "reclaim", "reclaim_once", "resolve_spec", "servings",
           "status", "tensors", "up", "with_table", "withdraw"]

PROBE_TIMEOUT = 2.0


class Refused(Exception):
    """A command that will not act, and the lines saying why; the first is the error."""

    def __init__(self, *lines: str) -> None:
        super().__init__(lines[0] if lines else "")
        self.lines = tuple(lines)


class Left(Refused):
    """A server `down` leaves running by rule, not by failure: an agent never takes one from under a holder or a request that is still
    going, and poolhouse never stops one it did not start."""


@dataclass(frozen=True, slots=True)
class Drafting:
    """The draft head a server is running, and what its counters say of it."""

    head: str = ""                       # the head file it was started with
    spec_type: str = ""                  # the speculation that head implements
    ahead: int | None = None             # tokens it guesses per verification pass
    metrics: bool | None = None          # whether the server answers /metrics
    counted: Speculative | None = None   # its counters since it came up
    note: str = ""                       # why multi-token prediction is on or off, from its lease
    own: str = ""                        # the drafter of an engine that starts its own, as it reported it

    @property
    def loaded(self) -> bool:
        """Whether the server drafts: a head named on its command line, or an engine's own drafter."""
        return bool(self.head or self.spec_type or self.own)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One server that is answering, and what a lease for it would do."""

    port: int
    base_url: str
    model: str | None = None
    quant: str | None = None
    context: int | None = None
    slots: int | None = None
    pid: int | None = None
    owner_pid: int | None = None
    holder_running: bool = False
    recorded: bool = False
    load_s: float | None = None
    warmup_s: float | None = None
    drafting: Drafting | None = None
    verdict: str = ""
    reason: str = ""
    log: str | None = None
    iq_warning: str | None = None
    device: str = ""
    kv_cache: str = ""
    kv_notes: tuple[str, ...] = ()
    engine: str = ""                      # the engine the lease record names, "" for a server with no record
    table: tablestate.Table | None = None  # what `with_table` measured of the model's lookup table


@dataclass(frozen=True, slots=True)
class Status:
    """What answered on the ports asked about, and what a lease for each would do."""

    ports: tuple[int, ...]
    servers: tuple[Snapshot, ...]
    foreign: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class Processes:
    """Every llama-server on this machine, and which of them a lease records."""

    found: tuple[dict[str, Any], ...]
    leased: frozenset[int]
    strays: tuple[dict[str, Any], ...]
    foreign: tuple[dict[str, int], ...]


@dataclass(frozen=True, slots=True)
class Resolved:
    """A spec with 'auto' answered, and a line per thing that was worked out."""

    spec: ServerSpec
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Started:
    """A server leased, the settings it is serving, and what the fleet was told."""

    info: ServerInfo
    spec: ServerSpec
    announced: str


@dataclass(frozen=True, slots=True)
class Stopped:
    """A server released: its port, the pid, whether that pid was running before it was stopped and whether it still is."""

    port: int
    base_url: str
    pid: int | None
    was_running: bool
    owner_pid: int | None = None
    still_running: bool = False


@dataclass(frozen=True, slots=True)
class Recorded:
    """One model measured at load, what it said, and the file it was written to."""

    model: str
    said: str
    where: Path


@dataclass(frozen=True, slots=True)
class Machine:
    """What a model may use here, what is installed, and what is held right now."""

    room: int
    total: int
    held: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class Limits:
    """What this machine allows, where that is written, and what a model may use."""

    lines: tuple[str, ...]
    where: Path
    machine: int
    room: int


def base_url_for(port: int) -> str:
    return f"http://{DEFAULT_HOST}:{port}"


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _float_or_none(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def drafting_of(base_url: str, entry: Mapping[str, Any], params: Any, note: str = "") -> Drafting:
    """The draft head a server was started with, and the counters it reports for it."""
    metrics = params.raw.get("endpoint_metrics") if params is not None else None
    head = str(entry.get("draft") or "")
    counted = read_speculative(base_url) if metrics else None
    return Drafting(head=Path(head).name if head else "",
                    spec_type=str(entry.get("spec_type") or ""),
                    ahead=_int_or_none(entry.get("draft_max")),
                    metrics=None if metrics is None else bool(metrics), counted=counted,
                    note=note)


def look(port: int, records: dict[int, dict], served: Mapping[int, Any] | None = None
         ) -> Snapshot | None:
    """What is serving on ``port``, or ``None`` when nothing answers there.

    ``served`` is `poolhouse.serve.process.every_server` by port; without it the snapshot
    says nothing about drafting, which the server itself does not report.
    """
    url = base_url_for(port)
    if not is_healthy(url, timeout=PROBE_TIMEOUT):
        return None

    params = serving_params(url)
    models = reported_models(url)
    entry = records.get(port) or {}

    reported = (params.model if params else None) or (models[0] if models else None)
    reported = reported or entry.get("model")
    owner = _int_or_none(entry.get("owner_pid"))

    return Snapshot(
        port=port,
        base_url=url,
        model=Path(str(reported)).name if reported else None,
        quant=params.quant if params else None,
        context=params.n_ctx if params else None,
        slots=params.total_slots if params else None,
        pid=_int_or_none(entry.get("pid")),
        owner_pid=owner,
        holder_running=pid_exists(owner),
        recorded=bool(entry),
        device=str(entry.get("device") or ""),
        kv_cache=str(entry.get("kv_cache") or ""),
        kv_notes=tuple(str(n) for n in entry.get("kv_notes") or ()),
        load_s=_float_or_none(entry.get("load_s")),
        warmup_s=_float_or_none(entry.get("warmup_s")),
        log=str(entry["log"]) if entry.get("log") else None,
        iq_warning=str(entry["iq_warning"]) if entry.get("iq_warning") else None,
        drafting=_drafting(url, entry, params, served),
        engine=str(entry.get("backend") or ""),
    )


def _drafting(url: str, entry: Mapping[str, Any], params: Any, served: Mapping[int, Any] | None) -> Drafting | None:
    """What the server on the port drafts with: an engine with its own drafter says so on its record; a llama-server's
    command line says so, when it is among ``served``."""
    engine = engines.ENGINES.get(str(entry.get("backend") or ""))
    if engine is not None and engine.drafts_itself:
        return Drafting(own=str(entry.get("mtp") or ""), note=str(entry.get("mtp_note") or ""))
    port = int(url.rsplit(":", 1)[-1])
    if served is None or port not in served:
        return None
    return drafting_of(url, served.get(port) or {}, params, str(entry.get("mtp_note") or ""))


def judge(manager: ServerManager, snapshot: Snapshot, spec: ServerSpec) -> Snapshot:
    """``snapshot`` with the verdict a lease for ``spec`` would reach."""
    try:
        info = manager.adopt(spec)
    except ServerFailed as exc:
        return replace(snapshot, verdict="refuse", reason=str(exc))
    return replace(snapshot, verdict="adopt" if info is not None else "start")


def with_table(snapshot: Snapshot, records: Mapping[int, Mapping[str, Any]]) -> Snapshot:
    """``snapshot`` with what is measured now of its model's lookup table (`tablestate.measure`); unchanged for a server with
    no record, or whose model has none."""
    entry = records.get(snapshot.port) or {}
    if not (model := str(entry.get("model") or "")):
        return snapshot
    found = hub.located(model, loose=True) or model
    return replace(snapshot, table=tablestate.measure(found, _int_or_none(entry.get("pid"))))


def cache_of(model: str) -> tuple[Path, int] | None:
    """The model root ``model`` lies under, with its weight bytes; the file's own
    directory when it is under none; None when neither is there."""
    from poolhouse.fleet.models import holding
    from poolhouse.hub import default_roots

    path = home.expand(str(model or ""))
    if not str(model or "").strip():
        return None
    for root in default_roots(home.home()):
        try:
            path.relative_to(root)
        except ValueError:
            continue
        if root.is_dir():
            return root, holding(root)[1]
    if path.parent.is_dir() and str(path.parent) not in ("", "."):
        return path.parent, holding(path.parent)[1]
    return None


def status(*, port: int, model: str = "", context: int = 0, parallel: int = 1) -> Status:
    """What answers on the recorded ports and ``port``, each judged for a lease of
    ``model`` at ``context`` and ``parallel`` -- or of whatever it already serves."""
    records = recorded_servers(lease_file())
    ports = sorted({*records, int(port)})
    manager = ServerManager(state_file=lease_file())
    served = {int(one["port"]): one for one in every_server() if not one.get("defunct")}

    found: list[Snapshot] = []
    foreign: list[dict[str, Any]] = []
    for one in ports:
        snapshot = look(one, records, served)
        if snapshot is None:
            continue
        if not snapshot.recorded:
            # a health-answering server this machine never leased -- the backend never kills
            # one, so it is reported and left alone rather than judged
            pids = server_pids_on_port(one)
            if pids:
                head = str((served.get(one) or {}).get("draft") or "")
                foreign.extend({"port": one, "pid": pid,
                                "draft": Path(head).name if head else ""} for pid in pids)
                continue
        wanted = model or snapshot.model
        if wanted:
            snapshot = judge(
                manager, snapshot,
                ServerSpec(model=wanted, port=one, context=context, parallel=parallel))
        found.append(with_table(snapshot, records))
    return Status(tuple(ports), tuple(found), tuple(foreign))


def processes() -> Processes:
    """Every llama-server on this machine, with the ones no lease records picked out."""
    records = recorded_servers(lease_file())
    found = every_server()
    strays = [o for o in found if o["port"] not in records and not o.get("defunct")]
    return Processes(tuple(found), frozenset(records), tuple(strays),
                     tuple({"port": o["port"], "pid": o["pid"]} for o in strays))


def beacon(root: str | Path | None = None) -> Serving | None:
    """The beacon under ``root`` (``traind`` in the state root when None), or None when that
    directory does not exist."""
    where = home.expand(root) if root else home.state("traind")
    return Serving(where / "serving.json") if where.is_dir() else None


def announce(root: str | Path | None, spec: ServerSpec) -> str:
    """Tell the fleet this machine is serving it. Returns a line to print, or ''."""
    try:
        known = beacon(root)
        if known is None:
            return ""
        known.register(spec.port, models=[str(spec.model)], slots=spec.parallel)
        return f"announced to the fleet on port {spec.port}"
    except Exception as exc:  # noqa: BLE001 - a server that works unannounced still works
        return f"could not announce it to the fleet: {exc}"


def withdraw(root: str | Path | None, port: int) -> str:
    """Take ``port`` out of the fleet's beacon; returns a line to print, or ''."""
    # A registration outlives the server it describes, and every member then pays a timeout
    # to find that out.
    try:
        known = beacon(root)
        if known is not None:
            known.unregister(port)
    except Exception as exc:  # noqa: BLE001 - a stale entry costs a member one timeout
        return f"  could not withdraw it from the fleet: {exc}"
    return ""


def alongside(model: str, asked: str, prefix: str, *, best: bool = False) -> str:
    """A file shipped with ``model`` whose name starts with ``prefix``, resolving 'auto'.

    An `hf:` reference is asked of the Hub; a local path is answered by looking in the
    model's own directory. ``best`` picks the most precise of several, which is what a
    vision projector wants and what alphabetical order gets wrong: `mmproj-BF16` beats
    `mmproj-F32` on the letter B.
    """
    if asked.lower() != "auto":
        return asked
    from poolhouse.hub import _precision, beside

    reference = str(model)
    if reference.startswith("hf:"):
        return beside("/".join(reference[3:].split("/")[:2]), prefix, best=best)
    # A Hub cache keeps one folder per revision, and a sharded download puts the weights in
    # a per-quantisation subfolder with the projector at the revision's root. A projector
    # comes from the model's own revision; a draft head from any revision.
    where = home.expand(reference).parent
    places: list[tuple[Path, str]] = [(where, f"{prefix}*.gguf"),
                                      (where.parent, f"{prefix}*.gguf")]
    revision = next((each for each in (where, *where.parents) if each.parent.name == "snapshots"), None)
    if revision is not None:
        places.append((revision, f"**/{prefix}*.gguf") if prefix.startswith("mmproj")
                      else (revision.parent, f"*/**/{prefix}*.gguf"))
    for here, pattern in places:
        found = sorted(each for each in here.glob(pattern) if each.is_file())   # a link whose bytes are gone is no file
        if prefix.startswith("mmproj") and found:   # a projector is another model's unless its name, or the one model beside it, says so
            shelf = revision.rglob("*.gguf") if revision else [*where.glob("*.gguf"), *here.glob("*.gguf")]
            names = [each.name for each in shelf]
            found = [each for each in found if naming.projector_fits(each.name, reference, names)]
        if found:
            return str(min(found, key=lambda f: _precision(f.name)) if best else found[0])
    return ""


def drafted(model: str, asked: str, *, borrows: bool | None = None,
            binary: str | Path | None = None) -> str:
    """The draft head to serve with ``model``, resolving 'auto'.

    'auto' is `hub.choose_head`'s decision for ``binary`` (``None``: the one `find_binary`
    would pick), and its reason is written to stderr. ``borrows`` overrides what the binary
    says. A head is named by the method it implements -- `mtp-`, `eagle3-` -- and
    `hub.spec_for` reads which `--spec-type` it needs.
    """
    if asked.lower() != "auto":
        return asked
    chosen = hub.choose_head(model, binary=binary, borrows=borrows)
    warn(f"draft head: {chosen.path or 'none'} -- {chosen.why}")
    return chosen.path


def manager_for(binary: str = "", build: str = "") -> ServerManager:
    """A manager over the named binary or build, or over whichever one is current."""
    from poolhouse.serve import backend as backend_module

    made = (backend_module.LlamaServerBackend(binary=binary or None, build=build or None)
            if (binary or build) else None)
    return ServerManager(made, state_file=lease_file())


def _binary_of(manager: ServerManager) -> Path | None:
    try:
        return manager.backend.binary
    except (BinaryNotFound, OSError):
        return None


def _head_for(spec: ServerSpec, manager: ServerManager) -> tuple[str, list[str]]:
    """The draft head 'auto' picks for ``spec``, and the lines saying why."""
    # The chooser is told which binary will serve: a head that borrows its target's
    # embeddings loads only under a named fork build.
    chosen = hub.choose_head(str(spec.model), binary=_binary_of(manager))
    build_said = "a fork build" if chosen.borrows else "mainline"
    notes = [f"draft head: {chosen.path} -- {chosen.why} (serving with {build_said})"
             if chosen.path else f"no draft head served -- {chosen.why}"]
    if chosen.note:
        hint = "" if chosen.borrows or chosen.path else " Serve with --build NAME to use one."
        notes.append(f"  {chosen.note}{hint}")
    return chosen.path, notes


def resolve_spec(spec: ServerSpec, *, manager: ServerManager) -> Resolved:
    """``spec`` with 'auto' answered for the draft head and the vision projector, the
    speculation kind read off the head, and the context YaRN would need."""
    notes: list[str] = []
    draft = str(spec.draft or "")
    if draft.lower() == "auto":
        draft, said = _head_for(spec, manager)
        notes += said
    asked_mmproj = str(spec.mmproj or "")
    if asked_mmproj.lower() == projector.NONE:
        spec, asked_mmproj = replace(spec, mmproj=None, vision=False), ""
    seeing = alongside(str(spec.model), asked_mmproj, "mmproj-", best=True)
    # A head implements one method and says which in its name.
    kind = str(spec.spec_type or "")
    if draft and not kind:
        from poolhouse.hub import spec_for

        kind = spec_for(draft)
    if asked_mmproj.lower() == "auto" and not seeing:
        notes.append("no vision projector is shipped beside that model; it will not read "
                     "pictures")
    template = spec.chat_template_file or chat_template_mod.written_beside(str(spec.model))
    if template and not spec.chat_template_file:
        notes.append("using a chat template that renders later system messages")
    spec = replace(spec, draft=draft or None, mmproj=seeing or None, spec_type=kind,
                   chat_template_file=template)
    spec, yarn_said = LlamaServerBackend.resolved_context(spec)
    if yarn_said:
        notes.append(yarn_said)
    return Resolved(spec, tuple(notes))


def preflight(spec: ServerSpec, *, manager: ServerManager) -> Any:
    """Every check a load would run, without starting or adopting anything."""
    if is_mlx(spec.model):
        return report_for(spec, limit_bytes=hub.room())
    binary = manager.backend.binary
    # a draft named by hf: file is fetched and served by path, exactly as start() does
    seen = projector.chosen(spec)
    if seen.note:
        warn(seen.note)
    return preflight_mod.Preflight(LlamaServerBackend.resolved_draft(seen.spec), binary=binary,
                                   limit_bytes=hub.room())


def up(spec: ServerSpec, *, manager: ServerManager, timeout: float | None = None,
       escalate: bool = False, anyway: bool = False, root: str | Path | None = None,
       say: Callable[[str], None] | None = None,
       on_event: Callable[[dict], None] | None = None) -> Started:
    """Lease a server for ``spec`` -- adopting one already up, or starting one -- record it
    under its own pid, and tell the fleet."""
    if say is not None:
        manager.say = say
    info = manager.lease(spec, timeout=timeout, escalate=escalate, anyway=anyway,
                         on_event=on_event, reason=f"serving {Path(str(spec.model)).name}")
    held = recorded_servers(lease_file()).get(info.port) or {}
    if not info.adopted or held.get("owner_pid") == os.getpid():
        # a server this process started, or an orphan it took over: on the record under the
        # server's own pid once this command has exited
        manager.detach(info)
    return Started(info, spec, announce(root, spec))


def servings(model: str = "", *, workload: str = "") -> list[Any]:
    """Every record of what scored best: every record, one workload's, or one model's -- with no
    workload named, every record that model has of its own, in workload order.

    Raises `Refused` when a model is named and nothing has measured it.
    """
    every = profile_mod.profiles()
    if workload:
        named = profile_mod.workload_named(workload)
        if not model:
            return [one for one in every if one.workload == named]
        found = profile_mod.profile_for(model, workload=named, records=every)
        if found is None:
            raise Refused(f"nothing measured for {model.rsplit('/', 1)[-1]} doing {named}, "
                          f"and nothing measured it for {profile_mod.ASK} either."
                          + profile_mod.how_measured())
        return [found]
    if not model:
        return every
    mine = []
    for named in profile_mod.WORKLOADS:
        found = profile_mod.profile_for(model, workload=named, records=every)
        if found is not None and found.workload == named:
            mine.append(found)
    if not mine:
        raise Refused(f"nothing measured for {model.rsplit('/', 1)[-1]}." + profile_mod.how_measured())
    return mine


def tensors(models: Iterable[str]) -> list[str]:
    """What each model file is made of, from its GGUF header alone."""
    out = []
    for one in models:
        try:
            out.append(tensors_mod.render_tensors(str(hub.located(one) or one)))
        except (OSError, ValueError, struct.error) as exc:
            raise Refused(f"cannot read {one}: {exc}") from exc
    return out


def measure(names: Sequence[str], *, spec: ServerSpec, backend: LlamaServerBackend,
            timeout: float | None = None, room: int = 0, draft: str = "",
            resident: tuple[int, int] = (0, 0)) -> list[Recorded]:
    """Serve each named model once at ``-lv 4`` and record what it allocated."""
    from poolhouse.serve.weights import weight_of

    out: list[Recorded] = []
    for named in names:
        model = str(hub.located(named) or named)
        # told which binary serves, as `up` is: a head that borrows its target's embeddings
        # is offered to a fork build and withheld from mainline
        try:
            serving_binary: Path | None = backend.binary
        except (BinaryNotFound, OSError):
            serving_binary = None
        head = drafted(model, draft, binary=serving_binary)
        kind = ""
        if head:
            from poolhouse.hub import spec_for

            kind = spec_for(head)
        one, _fit = fitted(replace(spec, model=model, draft=head or None, spec_type=kind))
        try:
            measured = measuring_mod.measure(one, backend=backend, timeout=timeout)
        except Exception as exc:
            raise Refused(f"could not measure {Path(model).name}: {exc}") from exc
        if not measured.measured:
            raise Refused(f"{Path(model).name} loaded but its log said nothing about a "
                          "cache. That is what a build too old for `-lv 4` looks like; "
                          "nothing was recorded.")
        record = fit_mod.Fit.of(
            # named as the person named it: a bare file name, the file in an hf: reference,
            # or a path's last part -- never the Hub cache's blob hash
            measured, model=Path(str(named).rsplit("/", 1)[-1]).name,
            weights=weight_of(hub.located(named) or model),
            draft=preflight_mod._ref_bytes(head or None), room=room,
            cache_type=kvcache.effective(one).said or measured.cache_type, spec=kind,
            context=one.context, parallel=one.parallel,
            # from the header, not the log: how much of this file is a gathered table
            table_bytes=tensors_mod.table_bytes(model),
            resident_peak=int(resident[0]), resident_after=int(resident[1]))
        out.append(Recorded(record.model, measured.said(), fit_mod.add(record)))
    return out


FIT_HEAD = (
    "# What fits\n\nMeasured at load, not estimated -- see "
    "`src/poolhouse/data/fit.json`.\n"
    "\nA model is smaller in memory than it is on disk, and the gap is tens of "
    "gigabytes on the models worth serving. llama.cpp mmaps the GGUF and copies "
    "into a device buffer only the tensors the backend takes; the rest stay mapped "
    "in the file and are paged, so they never appear in 'Real Mem'. Where a block "
    "below says *on disk / in GPU memory / mapped on the CPU*, those three numbers "
    "come from the load log's own `load_tensors: ... model buffer size` lines, and "
    "the one that has to fit beside the KV cache is the middle one.\n"
    "\nThe usual culprits are a lookup table that is gathered rather than "
    "multiplied (`Qwen3.8-Flash-Next`'s `per_layer_token_embd.weight` is a single "
    "26.8G n-gram table, paged a row at a time as distinct n-grams turn up), a "
    "tensor type the backend has no kernel for, an output layer that was not "
    "offloaded, and anything past `--n-gpu-layers`. "
    "`poolhouse-serve fit MODEL --tensors` totals a file's tensors by type and by "
    "what they are for, and needs nothing running.\n")


def fit_markdown(contexts: Sequence[int], rooms: Sequence[int], *, here: int,
                 drawn: str = "") -> str:
    """Every measured record as Markdown: this machine first, then a section per room."""
    every = fit_mod.records()
    head = FIT_HEAD
    if drawn:
        # The chart sits beside the file it is named in, so the Markdown refers to it by
        # name alone and the pair can be moved together.
        head += f"\n![How many fit, and what it costs]({Path(drawn).name})\n"
    parts = [head + f"\n## This machine ({human_bytes(here)})\n\n"
             + fit_mod.render(every, list(contexts), here, True)]
    for asked in rooms:
        if asked != here:
            parts.append(f"## A machine with {human_bytes(asked)}\n\n"
                         + fit_mod.render(every, list(contexts), asked, True))
    return "\n\n".join(parts) + "\n"


def fit_page(name: str = "") -> Any:
    """The fit page on loopback: the same routes the app mounts, on a free port."""
    from poolhouse.fleet.ui import serve_page

    return serve_page(name=name or platform.node() or "this machine")


def memory() -> Machine:
    """What a model may use here, what is installed, and what is held right now."""
    from poolhouse.hub import room, total_memory

    now = room()
    return Machine(now, total_memory(), machine_memory() if now else None)


def adopt_unmanaged(mode: str) -> None:
    """Set whether the broker adopts llama-servers it did not start: off or auto."""
    limits_mod.changed(adopt_unmanaged=mode)


def limits(*, memory_size: str = "", servers: int | None = None, slots: int | None = None,
           idle: str = "", clear: bool = False) -> Limits:
    """Set whatever is named, then read back what this machine allows.

    Every limit is off until somebody sets one. Raises `Refused` on a size or a length of
    time that cannot be read.
    """
    from poolhouse.hub import machine_room

    if clear:
        return Limits((), limits_mod.clear(), 0, 0)

    asked: dict[str, Any] = {}
    if memory_size:
        try:
            asked["memory_bytes"] = fit_mod.parse_room(memory_size)
        except ValueError as why:
            raise Refused(str(why)) from why
    if idle:
        seconds = parse_duration(idle)
        if seconds is None:
            raise Refused(f"cannot read {idle!r} as a length of time; try 10m")
        asked["idle_s"] = seconds
    for name, value in (("servers", servers), ("slots", slots)):
        if value is not None:
            asked[name] = int(value)
    if asked:
        limits_mod.changed(**asked)

    read_back = limits_mod.read()
    machine = machine_room()
    return Limits(tuple(read_back.said()), limits_mod.where(), machine,
                  read_back.room(machine))


def reclaim(*, idle: str = "") -> tuple[float, Any]:
    """The idle seconds to reclaim after, and a fresh watcher to look with.

    Raises `Refused` when no idle time is given and none is set.
    """

    older = parse_duration(idle) if idle else limits_mod.read().idle_s
    if not older:
        raise Refused("no idle time given and none is set; nothing to reclaim "
                      "(poolhouse-serve limits --idle 10m)")
    return older, reclaim_mod.Idleness()


def reclaim_once(older: float, watcher: Any, *, settle: float = 0.0,
                 say: Callable[[str], None] = print) -> Any:
    """One pass: look at what is recorded, wait ``settle`` seconds, stop what is idle."""
    watcher.look(dict(recorded_servers(lease_file())))
    if settle:
        time.sleep(settle)
    return reclaim_mod.reclaim_idle(older_than=older, idleness=watcher, say=say)


def down(port: int, *, root: str | Path | None = None, manager: ServerManager | None = None,
         leaving: Collection[str] = ()) -> tuple[Stopped, str]:
    """Stop the server this machine recorded on ``port``, remove its record and withdraw it from the fleet. `Refused`, with
    the broker's answer where it gave one, when the broker will not stop it or its process runs on. A recorded pid that is no
    longer that server is not signalled: only the record is removed. ``manager`` is the one whose records and broker hold the server
    when this process started it through its own broker (the app does); the machine's records and broker otherwise. ``leaving`` are
    the leases of the caller's own that this stop ends, which an agent's stop does not count as somebody else's use."""
    state_file = manager.state_file if manager is not None else lease_file()
    entry = recorded_servers(state_file).get(port)
    url = base_url_for(port)

    if entry is None:
        if not is_healthy(url, timeout=PROBE_TIMEOUT):
            raise Refused(f"nothing is serving on port {port}.")
        held = server_pids_on_port(port)
        where = f" (pid {held[0]})" if held else ""
        raise Refused(f"something is serving on {url}{where}, and this machine has no "
                      "record of starting it.", "  stop it the way it was started.")

    if entry.get("unmanaged"):
        raise Left(f"{url} was adopted and not started by poolhouse, so poolhouse does not "
                   "stop it.", "  stop it the way it was started.")
    owner = _int_or_none(entry.get("owner_pid"))
    pid = _int_or_none(entry.get("pid"))
    # the broker that holds the lease: the machine's, over its socket; or this process's own, which it started the server through
    own = manager.broker if manager is not None else None
    via = (broker_wire if owner is not None and owner == broker_wire.running()
           else own if isinstance(own, Broker) and port in own.servers else None)
    # a person's `down` stops the server; an agent's never takes one from under whoever holds it. The broker that owns the record is
    # not a user of the server it manages: only a lease somebody else holds is.
    if caller.marked() and (used := inuse.why_in_use(port, entry, state_file, inuse.Asking(asker=owner if via is not None else 0, leaving=leaving))):
        raise Left(f"{url} is left running: {used}.", "  it stops once they let go.")
    if pid is None and admission.live(entry):
        raise Refused(f"{url} is still starting; it has no server process to end yet.", "  run this again once it is up.")
    if via is None and owner is not None and owner != pid and pid_exists(owner):
        raise Refused(f"{url} is held by process {owner}, which is still running.",
                      "  that process started it and will stop it.")

    ours = same_process(entry)   # asked before the stop: whether the recorded pid is still the server the record was written for
    answer = via.stop(port, force=True) if via is not None else {"unknown": True}
    if answer.get("unknown"):   # no broker holds it: only a process the record proves to be that server is ended
        if ours:
            inuse.stopped(port, pid, "asked to stop it, and no broker holds it")
            stopping.stop_server(Children(), port, pid)
        answer = {"stopped": True}
    refused = "" if answer["stopped"] else str(answer.get("why"))
    if ours and (pid_exists(pid) if refused else stopping.runs_on(entry)):
        raise Refused(f"{url} is still running (pid {pid}): {refused or 'it did not end when it was stopped'}.",
                      "  its record is kept; run this again once it can be stopped.")
    if refused:
        raise Refused(f"{url} was not stopped: {refused}.",
                      f"  the server its record was written for (pid {pid}) is not running; the record is kept.")
    kept = _drop_record(port, pid, via, state_file)
    return Stopped(port, url, pid, ours, owner), "\n".join(filter(None, (kept, withdraw(root, port))))


def _drop_record(port: int, pid: int | None, via: Any, state_file: Path) -> str:
    """Remove the record of a server that has ended, the holding broker's copy (``via``) first so that it is not written back; what to
    say when that copy could not be dropped."""
    said = ""
    if via is not None:
        try:
            via.forget(port, pid)
        except (broker_wire.BrokerError, OSError) as why:
            said = f"  the broker did not drop its copy of the record: {why}"
    ServerManager(state_file=state_file).drop_record(port, pid)
    return said


def orphans(*, root: str | Path | None = None) -> list[tuple[Stopped, str]]:
    """Stop every recorded server whose leasing process has gone, saying which still run; leave every other."""
    records = recorded_servers(lease_file())
    found = [(port, entry) for port, entry in sorted(records.items())
             if orphaned(entry) and not inuse.why_in_use(port, entry, lease_file())]
    manager = ServerManager(state_file=lease_file())
    out = []
    for port, entry in found:
        url = base_url_for(port)
        pid = int(entry["pid"])
        manager.release(ServerInfo(base_url=str(entry.get("base_url") or url), port=port,
                                   pid=pid, backend=str(entry.get("backend") or "")))
        left = stopping.runs_on(entry) is not None
        out.append((Stopped(port, url, pid, True, _int_or_none(entry.get("owner_pid")), left),
                    "" if left else withdraw(root, port)))
    return out


def escalate(port: int, *, add: int = 1, room: str = "", timeout: float | None = None,
             slot_save_path: str = "",
             on_event: Callable[[dict], None] | None = None) -> ServerInfo:
    """Grow the slots the server on ``port`` holds, keeping every live conversation."""
    manager = ServerManager(state_file=lease_file())
    base_url = base_url_for(port)
    if not is_healthy(base_url, timeout=PROBE_TIMEOUT):
        raise Refused(f"nothing is answering on port {port} to escalate")
    params = serving_params(base_url)
    if params is None or not params.model or params.n_ctx is None or params.total_slots is None:
        raise Refused(f"port {port} does not say enough about its own settings to escalate "
                      "-- is /props answering, with --slots enabled?")
    held = recorded_servers(lease_file()).get(port) or {}
    cap = int(held.get("context_per_slot") or 0)   # a shared cache: its total is not the slots' sum
    current = ServerSpec(model=params.model, port=port,
                         context=int(held["context"]) if cap else int(params.n_ctx) * int(params.total_slots),
                         context_per_slot=cap or None, kv_unified=True if cap else None,
                         parallel=int(params.total_slots),
                         slot_save_path=slot_save_path or str(default_slot_save_path()))
    return manager.escalate(current, add_slots=max(1, int(add)),
                            room=fit_mod.parse_room(room) if room else None,
                            timeout=timeout,
                            on_event=on_event)
