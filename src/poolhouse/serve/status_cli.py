"""``poolhouse-serve status``: what is serving, what its draft head is keeping, and what a
lease would do."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from poolhouse import home, hub, procscan
from poolhouse.client import is_healthy, reported_models
from poolhouse.client.counters import Speculative, read_speculative
from poolhouse.client.health import serving_params
from poolhouse.command import flag, option
from poolhouse.hub import pretty_name
from poolhouse.log import say
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import engines, holding, lease_cli, provenance, tablestate
from poolhouse.serve.backend import ServerFailed, ServerSpec, logs_of
from poolhouse.serve.broker import BrokerError
from poolhouse.serve.contextsize import parse_context
from poolhouse.serve.manager import ServerManager
from poolhouse.serve.ports import PROBE_TIMEOUT, base_url_for, server_pids_on_port
from poolhouse.serve.process import every_server
from poolhouse.serve.quant_guard import status_note
from poolhouse.units import human_bytes

__all__ = ["OPTIONS", "Drafting", "Processes", "Snapshot", "Status", "cache_of", "cmd_status", "drafting_of", "judge", "look",
           "processes", "status", "with_table"]

_SPEC = ServerSpec(model="")
DEFAULT_PORT = _SPEC.port
DEFAULT_CONTEXT = _SPEC.context
DEFAULT_PARALLEL = _SPEC.parallel

OPTIONS = [
    option("port", default=DEFAULT_PORT,
           help=f"port to check besides the recorded ones (default: {DEFAULT_PORT})"),
    option("model", help="ask what leasing this model would do (default: whatever is "
                         "already serving)"),
    option("context", type=parse_context, default=DEFAULT_CONTEXT,
           help="the context that lease would ask for -- 32768, 256k, 1m "
                "(default: none asked, so whatever the server holds is judged as it is)"),
    option("parallel", default=DEFAULT_PARALLEL,
           help=f"the slots that lease would ask for (default: {DEFAULT_PARALLEL})"),
    flag("--every", action="store_true",
         help="every llama-server process on this machine, leased or not -- a stray "
              "one holds memory a lease cannot see"),
    option("json", help="print one JSON object instead of the human listing"),
]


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
        holder_running=procscan.alive(owner),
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


def _lease_line(snapshot: Snapshot) -> str:
    if not snapshot.recorded:
        return "none on record -- 'poolhouse-serve down' will not stop this server"
    pid = f"server pid {snapshot.pid}" if snapshot.pid else "server pid not recorded"
    if snapshot.owner_pid is None:
        return pid
    if snapshot.owner_pid == snapshot.pid:
        return f"{pid}, started by 'poolhouse-serve up'"
    if snapshot.holder_running:
        return f"{pid}, held by process {snapshot.owner_pid}"
    return (f"{pid}, orphaned -- the process that started it (pid {snapshot.owner_pid}) "
            "has gone; 'poolhouse-serve down --orphans' stops it")


def _verdict_line(snapshot: Snapshot, model: str, parallel: int) -> str:
    slots = f" --parallel {parallel}" if int(parallel or 1) != 1 else ""
    ask = f"'poolhouse-serve up {model}{slots}'"
    if snapshot.verdict == "adopt":
        return f"{ask} would adopt this server"
    if snapshot.verdict == "refuse":
        return f"{ask} would be refused -- {snapshot.reason}"
    return f"{ask} would start its own server"


def _say_processes(as_json: bool) -> int:
    """``status --every``: every llama-server on this machine, leased or not."""
    from poolhouse.fleet.models import sized

    got = processes()
    if as_json:
        say(json.dumps({"serving": bool(got.found), "servers": list(got.found),
                        "foreign": list(got.foreign)}, indent=2))
        return 0 if got.found else 1
    if not got.found:
        say("no llama-server is running on this machine.")
        return 1
    for one in got.found:
        if one.get("defunct"):
            # a zombie holds no memory and answers no port; it is waiting to be reaped
            say(f"  pid {one['pid']}  defunct -- exited, not yet reaped; holds nothing")
            continue
        leased = "leased" if one["port"] in got.leased else "NOT leased -- nobody records it"
        rss = f"{one['rss'] / 2**30:.1f}G" if one["rss"] else "?"
        say(f"  :{one['port']}  pid {one['pid']}  {pretty_name(one['model']) or '?'}  "
            f"{rss} resident  {leased}  ({one['binary']})")
        cache = cache_of(one["model"])
        if cache is not None:
            say(f"      cache  {cache[0]}  ({sized(cache[1])})")
        if one["port"] not in got.leased:
            say(f"    unmanaged -- pid {one['pid']}, not started by poolhouse; reported and left alone")
    if got.strays:
        say(f"  {len(got.strays)} not leased: 'poolhouse-serve down --port N' stops one")
    return 0


def _drafting_lines(drafting: Drafting | None) -> list[str]:
    """What `status` says about a server's draft head: what it is, and how much is kept."""
    if drafting is None:
        return []
    if drafting.own:
        return [f"  drafting {drafting.own}, the engine's own", "           " + drafting.note]
    if not drafting.loaded:
        return ["  drafting no draft head -- " + (drafting.note
                or "every token is written by the model itself")]
    named = [drafting.head or ("the weights' own MTP layer" if drafting.spec_type == "draft-mtp"
                               else "a head the command line does not name")]
    if drafting.spec_type:
        named.append(drafting.spec_type)
    if drafting.ahead is not None:
        named.append(f"{drafting.ahead} token(s) ahead per pass")
    return [f"  drafting {', '.join(named)}", "           " + _kept_line(drafting)]


def _kept_line(drafting: Drafting) -> str:
    """How much of the draft the model has kept since this server came up."""
    if not drafting.metrics:
        return ("acceptance unknown: this server was started without --metrics, so it "
                "reports no counters")
    counted = drafting.counted
    if counted is None:
        return "acceptance unknown: this server answered no counters"
    if not counted.drafts:
        return "nothing drafted yet since the server came up"
    return (f"{(counted.acceptance or 0) * 100:.1f}% of drafted tokens kept since the server "
            f"came up (higher is better), "
            f"{counted.tokens_per_draft or 0:.1f} tokens per verification pass")


def _broker_servers() -> list[dict]:
    """The servers and holders the running broker reports; none when no broker is running."""
    try:
        return list(lease_cli.snapshot()["servers"])
    except (BrokerError, OSError, KeyError):
        return []


def _say_leases(held: list[holding.Hold]) -> None:
    """Each lease `poolhouse-serve up` holds: who, what, how much memory, since when, why, and
    everyone else using its server."""
    servers = _broker_servers()
    for one in held:
        since = time.strftime("%F %T", time.localtime(one.since)) if one.since else "-"
        where = f"port {one.port}" if one.port else one.status
        device = next((s.get("device") for s in servers if s["port"] == one.port), "")
        where += f" on {device}" if device else ""
        say(f"lease {one.id}  {Path(one.model).name}  context {one.context:,}  {where}  "
            f"held by pid {one.pid}  {human_bytes(one.memory) if one.memory else 'memory unmeasured'}"
            f"  since {since}" + (f"  idle {one.idle_s:.0f}s" if one.idle_s else ""))
        for line in provenance.lines(one.why):
            say(line)
        users = [*holding.joined(one.id), *lease_cli.other_holders(servers, one.port, besides=one.lease)]
        for other in users:
            say(f"  also used by {other.get('requester')} (pid {other.get('pid')}): {other.get('reason')}")


def cmd_status(args: argparse.Namespace) -> int:
    if getattr(args, "every", False):
        return _say_processes(bool(args.json))

    found = status(port=args.port, model=args.model, context=args.context,
                       parallel=args.parallel)
    held = holding.holds()
    if args.json:
        say(json.dumps(
            {"serving": bool(found.servers) or bool(found.foreign),
             "leases": [asdict(h) for h in held],
             "ports_checked": list(found.ports),
             "servers": [asdict(s) for s in found.servers],
             "foreign": list(found.foreign)},
            indent=2))
        return 0 if (found.servers or found.foreign) else 1

    _say_leases(held)
    if not found.servers and not found.foreign:
        say("nothing is serving on port " + ", ".join(str(p) for p in found.ports) + ".")
        say(f"  'poolhouse-serve up <model>' would start one on port {args.port}.")
        for port in found.ports:
            written = logs_of("llama-server", port)
            if written:
                say(f"  the last server on port {port} wrote {written[-1]}")
        return 1

    for snapshot in found.servers:
        quant = f"  ({snapshot.quant})" if snapshot.quant else ""
        say(snapshot.base_url)
        say(f"  model    {snapshot.model or 'not reported'}{quant}")
        if snapshot.engine:
            say(f"  engine   {snapshot.engine}")
        say(f"  context  {snapshot.context if snapshot.context is not None else 'not reported'}"
            " per slot")
        say(f"  slots    {snapshot.slots if snapshot.slots is not None else 'not reported'}")
        say(f"  device   {snapshot.device or 'not recorded'}")
        for line in tablestate.lines(snapshot.table):
            say(line)
        if snapshot.kv_cache:
            say(f"  kv cache {snapshot.kv_cache}"
                + "".join(f"  ({note})" for note in snapshot.kv_notes))
        say(f"  lease    {_lease_line(snapshot)}")
        if snapshot.iq_warning:
            say(f"  WARNING  {status_note(snapshot.iq_warning)}")
        if snapshot.log:
            say(f"  log      {snapshot.log}")
        if snapshot.load_s is not None:
            warm = f", warm-up {snapshot.warmup_s:.1f}s" if snapshot.warmup_s is not None else ""
            say(f"  loaded   in {snapshot.load_s:.1f}s{warm}")
        for line in _drafting_lines(snapshot.drafting):
            say(line)
        if snapshot.verdict:
            say("  " + _verdict_line(snapshot, args.model or snapshot.model or "<model>",
                                     args.parallel))
    for held in found.foreign:
        say(base_url_for(held["port"]))
        say(f"  unmanaged -- pid {held['pid']}, not started by poolhouse; reported and left alone")
        say("  drafting " + (f"{held['draft']}, from its command line"
                             if held.get("draft") else
                             "no draft head -- every token is written by the model itself"))
    return 0
