"""``poolhouse-serve up|down|escalate|build``: starting a server, adopting one, growing its
slots in place, stopping it, and switching the binary it is served by."""

from __future__ import annotations

import argparse
import json
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from poolhouse import caller, hub, limits as limits_mod, optional, platform
from poolhouse.client import is_healthy, thinking
from poolhouse.client.health import serving_params
from poolhouse.command import Refused, flag, option
from poolhouse.fleet.serving import announce
from poolhouse.log import say, warn
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import (
    build,
    engines,
    fit,
    freeing,
    guarded,
    holding,
    kvcache,
    mtp,
    plan_cli,
    preflight,
    projector,
    quant_guard,
    warm,
)
from poolhouse.serve.backend import LlamaServerBackend, ServerFailed, ServerInfo, ServerSpec
from poolhouse.serve.binary import BinaryNotFound
from poolhouse.serve.contextsize import parse_context
from poolhouse.serve.events import Caller, Growth
from poolhouse.serve.fitted import fitted
from poolhouse.serve.kvcache import DEFAULT_KV_CACHE
from poolhouse.serve.manager import ServerManager, manager_for
from poolhouse.serve.mlx_tree import report_for
from poolhouse.serve.mlxref import is_mlx
from poolhouse.serve.ports import PROBE_TIMEOUT, base_url_for
from poolhouse.serve.profile import ASK, WORKLOADS, profile_for, resolved
from poolhouse.serve.quant_guard import BlockedQuant
from poolhouse.serve.resolving import resolve_spec
from poolhouse.serve.serving import split_cache_type
from poolhouse.serve.slotdump import default_slot_save_path
from poolhouse.units import human_bytes, parse_duration

__all__ = ["OPTIONS_BUILD", "OPTIONS_DOWN", "OPTIONS_ESCALATE", "OPTIONS_UP",
           "cmd_build", "cmd_down", "cmd_escalate", "cmd_hold", "cmd_up", "from_profile"]

_SPEC = ServerSpec(model="")
DEFAULT_PORT = _SPEC.port
DEFAULT_CONTEXT = _SPEC.context
DEFAULT_PARALLEL = _SPEC.parallel


def from_profile(args: argparse.Namespace, model: str,
                 workload: str = "") -> tuple[object | None, list[str]]:
    """Fill every flag ``up`` was not given from this model's profile for ``workload``.

    Only the startup half: the draft depth goes in as the server's default, and a caller
    that can override it per request sends its own. "Not given" is "still the parser's own
    default", which is the only thing argparse can be asked afterwards. Returns the profile
    (or None) and one line per field it filled. The profile's context and slots were measured
    for one workload, so they apply only when the person named a workload (``--workload``);
    otherwise the context is the fit for this machine and the line says so.
    """
    found = profile_for(model, workload=workload or ASK)
    if found is None:
        return None, []
    # One slot holds the whole measured cache unless --parallel was given, in which case
    # each of those slots gets what one measured slot got.
    slots = int(getattr(args, "parallel", DEFAULT_PARALLEL) or DEFAULT_PARALLEL)
    serving = found.serving(slots=slots, resolve=False)
    # The head is recorded by file name and llama-server needs a path. 'auto' is left
    # alone: `resolve_spec` answers it, and it has to know which binary will serve.
    head = found.draft
    if head and head.lower() != "auto":
        head = resolved(model, head, "", build=found.build)[0]
    # dest -> the value the profile would have, for the flags whose default `up` defines
    wanted = {
        "context": serving.context,
        "parallel": max(1, slots),
        "build": found.build,
        "draft": head,
        "spec": found.spec_type,
        "spec_n_max": found.spec_draft_max,
        "spec_p_min": found.spec_p_min,
        "kv": found.cache_type,
        "draft_kv": found.draft_cache_type,
        "mmproj": found.mmproj,
        "reasoning_budget": found.reasoning_budget,
    }
    if not getattr(args, "workload", ""):
        del wanted["context"], wanted["parallel"]
    defaults = {"context": DEFAULT_CONTEXT, "parallel": DEFAULT_PARALLEL, "build": "",
                "draft": "", "spec": "", "spec_n_max": None, "spec_p_min": None, "kv": "",
                "draft_kv": "", "mmproj": "", "reasoning_budget": None}
    took: list[str] = []
    for dest, value in wanted.items():
        if value in (None, "", ()) or getattr(args, dest, None) != defaults[dest]:
            continue
        setattr(args, dest, value)
        took.append(f"{dest} {value}")
    if found.extra_args:
        took.append(" ".join(found.extra_args))
    if serving.note:
        took.append(serving.note)
    if not getattr(args, "workload", ""):
        took.append(f"context and slots are the fit for this machine, not the {found.slot_context:,} "
                    f"x {max(1, found.parallel)} measured for {found.workload} "
                    "(--workload applies them)")
    return found, took


_EVENT_LINES = {
    "loading": lambda e: f"loading {e.get('model', '')} ({e.get('slots', 1)} slot(s))",
    "ready": lambda e: (
        f"ready in {e['load_s']:.1f}s" if e.get("load_s") is not None else "ready"),
    "escalating": lambda e: (
        f"escalating {e.get('from_slots')} -> {e.get('to_slots')} slot(s) by "
        f"{e.get('mode')} -- {e.get('reason', '')}"),
    "saving": lambda e: f"saving slot {e.get('slot')} ({e.get('tokens', 0):,} tokens)",
    "summarizing": lambda e: f"summarising slot {e.get('slot')} ({e.get('tokens', 0):,} tokens)",
    "summarized": lambda e: (
        f"summarised slot {e.get('slot')} to {e.get('tokens', 0):,} words: "
        f"{e.get('summary', '')}"),
    "stopping": lambda e: "stopping the old server",
    "restoring": lambda e: f"restoring slot {e.get('slot')} ({e.get('mode', 'cache')})",
    "done": lambda e: f"now serving {e.get('slots')} slot(s)",
}


def _print_event(event: dict) -> None:
    """One line per step, as it happens -- ``up``'s and ``escalate``'s own progress."""
    said = _EVENT_LINES.get(str(event.get("event")))
    warn(said(event) if said else str(event.get("event")))


def _asked_spec(args: argparse.Namespace, model: str, extra: tuple[str, ...]) -> ServerSpec:
    """The spec ``up`` was asked for, before 'auto' is answered."""
    kv = str(getattr(args, "kv", "") or "")
    draft_k, draft_v = split_cache_type(str(getattr(args, "draft_kv", "") or ""))
    kv_k, kv_v = split_cache_type(kv)
    draft = str(getattr(args, "draft", "") or "")
    plain = draft.lower() == "none" or str(getattr(args, "spec", "") or "").lower() == "none"
    return ServerSpec(
        model=model, port=args.port, context=args.context, parallel=args.parallel,
        draft=None if plain else draft or None,
        mtp=False if plain or not getattr(args, "mtp", True) else None,
        mmproj=str(getattr(args, "mmproj", "") or "") or None,
        spec_type="" if plain else str(getattr(args, "spec", "") or ""),
        cache_type_k=kv_k or DEFAULT_KV_CACHE, cache_type_v=kv_v or DEFAULT_KV_CACHE,
        spec_draft_type_k=draft_k or DEFAULT_KV_CACHE,
        spec_draft_type_v=draft_v or DEFAULT_KV_CACHE,
        kv_unified=getattr(args, "kv_unified", None),
        embedding=bool(getattr(args, "embedding", False)),
        reranking=bool(getattr(args, "reranking", False)),
        spec_draft_max=getattr(args, "spec_n_max", None),
        spec_p_min=getattr(args, "spec_p_min", None),
        spec_tree=getattr(args, "spec_tree", None),
        spec_draft_ngl=getattr(args, "draft_ngl", None),
        lookup_dynamic=str(getattr(args, "lookup_cache", "") or "") or None,
        override_tensor=tuple(getattr(args, "on_cpu", []) or ()),
        reasoning_budget=getattr(args, "reasoning_budget", None),
        # the server's own flags: a profile's (`up` has no flag of its own for `-ub 2048`),
        # and the MLX tree server's `--ngram-rows`
        extra_args=(*extra, *(("--ngram-rows",) if getattr(args, "ngram_rows", False) else ())),
        cpu_moe=bool(getattr(args, "cpu_moe", False)),
        n_cpu_moe=getattr(args, "n_cpu_moe", None))


OPTIONS_UP = [
    flag("--no-repin", action="store_true", help="never pin a changed local file again (a program passes it)"),
    flag("model", help="path to a .gguf file, or hf:owner/repo/file.gguf"),
    flag("--engine", default="", choices=["", *sorted(engines.ENGINES)], metavar="NAME",
         help="serve with another engine than llama.cpp: strata (Qwen3.8-Flash-Next on Apple silicon or an NVIDIA card; "
              "installed and prepared the first time, drafting with --draft mtp or dflash2, the best one when left out), vllm "
              "or sglang"),
    flag("--engine-option", action="append", default=[], metavar="FLAG=VALUE",
         help="an option of the --engine's own, passed on once checked, e.g. --engine-option=--expert-cache=96; repeatable"),
    option("port", default=0,
           help="a port you would like. The broker picks the port and uses this one only "
                "when it is free; a port held by another process is never taken or "
                "fought over (default: the broker picks)"),
    option("context", type=parse_context, default=DEFAULT_CONTEXT,
           help="tokens across all slots -- 32768, 256k, 1m (default: the largest this "
                "machine holds safely for the model and the slots, up to what the model "
                "trained at; `poolhouse-serve fit` and `plan` show the arithmetic). Beyond "
                "what the model trained at, YaRN is turned on by itself; it scales every "
                "position, so shorter conversations on this server pay for it too"),
    option("parallel", default=DEFAULT_PARALLEL,
           help=f"slots to serve at once, each with its share of the context "
                f"(default: {DEFAULT_PARALLEL}; `poolhouse-serve escalate` grows a running "
                "server)"),
    flag("--escalate", action="store_true",
         help="refused: `poolhouse-serve escalate PORT` grows the slots of a server you hold"),
    flag("--wait", action=argparse.BooleanOptionalAction, default=True,
         help="when memory is short the lease queues behind the others: --wait (the "
              "default) prints the queue position and waits for the server, --no-wait "
              "returns at once with the lease queued"),
    flag("--patience", type=float, default=holding.DEFAULT_WAIT_S, metavar="SECONDS",
         help="how long the lease may wait in the queue before it is given up "
              "(default: %(default)s)"),
    flag("--idle", default="", metavar="DURATION",
         help="release the lease after the server has been unused this long, e.g. 10m "
              "(default: `poolhouse-serve limits --idle`, else held until `down`)"),
    option("json", help="print one JSON object instead of the human line"),
    flag("--preflight-only", action="store_true",
         help="run every check a load would run -- shards present, architecture this "
              "build reads, an estimate against what this machine may use, every flag "
              "the build accepts -- and print the report without starting or adopting "
              "anything. Exits 0 or 1"),
    flag("--root", default=None,
         help="the fleet root whose beacon to announce in, when there is one "
              "(default: traind under the state root)"),
    flag("--binary", default="", metavar="PATH",
         help="the llama-server to run, when the one on PATH cannot read this model. A "
              "release lags master by an architecture or two: gemma-4 and qwen3moe are "
              "in the current release, qwen4exp is not, so Qwen3.8-Flash-Next needs a "
              "build from master and says 'unknown model architecture' without one"),
    flag("--build", default="", metavar="NAME",
         help="serve with a named build 'poolhouse-serve build --name NAME' made -- a "
              "fork kept beside 'current' rather than replacing it, e.g. a fork whose "
              "fixes have not reached mainline yet. Ignored if --binary is also given"),
    flag("--mmproj", default="", metavar="PATH_OR_AUTO",
         help="the vision projector, so the model can read a picture. Left out, the one "
              "shipped with the model is loaded when it fits beside the memory servers are "
              "admitted against, and never with --cache-reuse. 'auto' asks for pictures: "
              "the most precise projector shipped, counted as the server's memory; prompt "
              "reuse and context shift are then off. A path or an hf: reference names "
              "another, 'none' serves text only. A server somebody holds is never "
              "restarted to add or remove one"),
    flag("--spec", default="", metavar="TYPE",
         help="how to guess ahead: an ngram-* kind needs no second model at all, "
              "proposing tokens it has already seen in the prompt, which suits work "
              "that copies from its context and costs no memory. ngram-simple, "
              "ngram-map-k, ngram-map-k4v, ngram-mod, ngram-cache, or a draft-* kind "
              "with --draft. Left unset, the server decides"),
    flag("--spec-n-max", type=int, default=None, metavar="N",
         help="tokens guessed ahead each step (server default 3)"),
    flag("--spec-p-min", type=float, default=None, metavar="P",
         help="the draft's minimum probability to be accepted (server default 0.00)"),
    flag("--spec-tree", type=int, default=None, metavar="W",
         help="guess ahead in a tree: expand W branches per depth, each proposing W "
              "children, up to --spec-n-max nodes, all verified in one pass. Needs "
              "--parallel 1 and a build carrying the tree patch"),
    flag("--on-cpu", action="append", default=[], metavar="PATTERN=BUFFER",
         help="keep tensors matching a pattern off the GPU, e.g. "
              "'per_layer_token_embd=CPU' for Qwen3.8-Flash-Next's 27G n-gram table on "
              "a discrete GPU whose VRAM it would not fit beside the weights. Never on "
              "unified memory (a Mac): there the CPU and GPU halves are the same RAM, "
              "the build already places the table where a gather is cheapest, and "
              "forcing it buys nothing. poolhouse sets none of these by itself. "
              "Repeatable. Read the tensor names from the model rather than guessing "
              "at the pattern"),
    flag("--cpu-moe", action="store_true",
         help="keep every Mixture-of-Experts weight on the CPU, which is how a 35B with "
              "3B active fits a machine that could not hold it all"),
    flag("--n-cpu-moe", type=int, default=None, metavar="N",
         help="keep the Mixture-of-Experts weights of the first N layers on the CPU"),
    flag("--plan", default="", choices=["", "auto"],
         help="auto: read the model's GGUF headers and this machine's card and RAM, set "
              "--on-cpu / --n-cpu-moe / --cpu-moe to what fits, and print what was chosen "
              "(`poolhouse-serve plan MODEL` shows the same placement for any machine). A "
              "placement flag given here wins and nothing is set"),
    flag("--ngram-rows", action="store_true",
         help="mlx: models with an n-gram table, off by default: also write the table as "
              "one record a row and read that (about 32 GB of disk and 70 s once for "
              "Qwen3.8-Flash-Next, kept for later loads; no end-to-end MLX timing exists, "
              "docs/serving.md)"),
    flag("--lookup-cache", default="", metavar="FILE",
         help="an n-gram cache kept on disk and updated as it generates, so what was "
              "learnt answering one question speculates the next. Only the ngram-cache "
              "kind uses it; the other ngram kinds look up the prompt itself and keep "
              "nothing"),
    flag("--draft-ngl", type=int, default=None, metavar="N",
         help="layers of the draft model to put on the GPU. Without it the draft runs "
              "where the server puts it by default, which can be the CPU -- and a "
              "draft slower than the model it is guessing for is a loss"),
    flag("--embedding", action="store_true",
         help="serve an embedding model (llama-server --embedding), the way the graph's "
              "vectors and the thread's recall want one"),
    flag("--reranking", action="store_true",
         help="serve a reranker (llama-server --reranking, answering /v1/rerank); it is "
              "never shared with a chat or embedding lease"),
    flag("--kv", default="", metavar="TYPE",
         help="what the KV cache is stored as. Default q8_0 for K and V (about half the "
              "memory of f16 at near-f16 quality; measured 2026-09-02 on Flash-Next, F1 "
              "unchanged, faster); f16 or q4_0 override it, and K/V sets the halves apart. "
              "Without flash attention, or on a head size with no kernel, V stays f16 and "
              "`up` says so; the recurrent state is not the KV and stays; MLX weights use "
              "the higher of the two as its bit width"),
    flag("--kv-unified", action=argparse.BooleanOptionalAction, default=None,
         help="one cache pool for every slot, masked per sequence, rather than a cache "
              "per slot; --no-kv-unified asks for the latter outright. Left unset, the "
              "build decides"),
    flag("--draft-kv", default="", metavar="TYPE",
         help="the head's own KV cache: q8_0 by default, f16 for full precision. "
              "One value sets both halves; K/V sets them separately"),
    flag("--mtp", action=argparse.BooleanOptionalAction, default=True,
         help="serve the model's own multi-token-prediction head when it has one that is "
              "trusted and loads (the default; POOLHOUSE_MTP=off turns it off everywhere). "
              "--no-mtp, --draft none and --spec none serve without"),
    flag("--draft", default="", metavar="MODEL_OR_AUTO",
         help="a small model to guess ahead, which the large one checks in one pass -- "
              "a path, an hf: reference, or 'auto' to use the draft head shipped beside "
              "the weights (the mtp- file in a QAT repository)"),
    flag("--reasoning-budget", type=int, default=None, metavar="TOKENS",
         dest="reasoning_budget",
         help="how many tokens a turn may think for before it is made to answer; 0 "
              "turns the thinking off. A ceiling on n_predict cuts the answer instead, "
              "which is the wrong end"),
    flag("--profile", action=argparse.BooleanOptionalAction, default=True,
         help="fill every flag not given from this model's measured profile -- the "
              "build, head, cache, thinking and llama-server flags that answered best "
              "(`poolhouse-serve profile MODEL` prints it). A flag given wins over the "
              "record. --no-profile serves the model bare, at this command's own "
              "defaults rather than the ones that measured best"),
    flag("--for", dest="reason", default="", metavar="TEXT",
         help="why this lease is taken, in one line; `status`, `leases` and `history` show it "
              "(default: $POOLHOUSE_LEASE_FOR, else none given)"),
    flag("--workload", default="", choices=["", *sorted(WORKLOADS)], metavar="WORKLOAD",
         help=f"which workload the profile is for: "
              f"{'; '.join(f'{k}, {v}' for k, v in WORKLOADS.items())}. Naming one also takes "
              f"the context and slots it was measured at (default: the {ASK} profile's "
              "settings, with the context fitted to this machine)"),
    flag("--iq", choices=quant_guard.MODES, default="",
         help="what an IQ-family quantisation on Apple silicon gets: warn (default; one "
              "warning, may be slower and less accurate than a K-quant), off (no warning) "
              "or block (refused). $POOLHOUSE_IQ sets the default"),
]


def fork_head(args: argparse.Namespace, model: str) -> None:
    """Serve ``model`` with the head and build the harness serves it with, when only a fork loads it.

    A head that borrows its target's embeddings is loaded by a fork build alone. So an ``up`` that
    named no binary, build, head or speculation, on a machine whose only heads for ``model`` borrow,
    takes the same `Head` a harness session does (`hub.heads_for`, the head's build included), and
    says which. Where the mainline ``current`` loads a head, that is left to `serve.mtp.plan`.
    """
    asked = ("binary", "build", "draft", "spec", "spec_tree", "embedding", "reranking")
    if any(getattr(args, name, None) for name in asked) or not getattr(args, "mtp", True) or not mtp.enabled():
        return
    heads = [one for one in hub.heads_for(model) if one.spec_type == mtp.KIND]
    head = hub.head_choice(model, "auto", heads=heads)
    if head is None or not head.build:
        return
    args.draft, args.spec, args.build = head.path, head.spec_type, head.build
    if getattr(args, "spec_n_max", None) is None:
        args.spec_n_max = head.depth
    warn(f"MTP on: {head.serving()} (the only head here borrows the model's embeddings, which a fork build loads)")


def cmd_up(args: argparse.Namespace) -> int:
    model = str(hub.located(args.model) or args.model)
    if model != str(args.model):
        warn(f"resolved {args.model} -> {model}")

    if getattr(args, "engine", ""):
        return _up_engine(args, model)

    profile = None
    if getattr(args, "profile", False):
        wanted = str(getattr(args, "workload", "") or ASK)
        profile, took = from_profile(args, model, wanted)
        if profile is None:
            warn(f"no measured profile for {model.rsplit('/', 1)[-1]} doing {wanted}; "
                 "serving as asked" + (f" -- `{write}` writes one from the store" if (
                     write := optional.command("poolhouse.bench", "report --profile")) else ""))
        else:
            warn(f"profile {profile.model} for {profile.workload}: "
                 + (", ".join(took) or "nothing left to fill"))
            if profile.note:
                warn(f"  {profile.note}")

    chosen = str(getattr(args, "binary", "") or "")
    fork_head(args, model)
    manager = manager_for(chosen, str(getattr(args, "build", "") or ""))
    extra = tuple(profile.extra_args) if profile is not None else ()
    manager.iq = str(getattr(args, "iq", "") or "")
    resolved_spec = resolve_spec(_asked_spec(args, model, extra), manager=manager)
    for note in resolved_spec.notes:
        warn(note)
    spec = resolved_spec.spec
    if getattr(args, "plan", "") == "auto":
        planned = _planned(args, spec)
        if isinstance(planned, int):
            return planned
        spec = planned

    spec, said = fitted(spec)
    if said:
        warn(said)

    if getattr(args, "preflight_only", False):
        try:
            report = preflight_report(spec, manager=manager)
        except (BinaryNotFound, OSError) as exc:
            warn(f"error: {exc}")
            return 2
        say(report.said())
        return 0 if report.ok else 1

    if getattr(args, "escalate", False):
        warn("error: up no longer grows a server; `poolhouse-serve escalate PORT` does")
        return 2
    return _lease(args, spec, manager, chosen=chosen, profile=profile)


def _up_engine(args: argparse.Namespace, model: str) -> int:
    """``up --engine``: the spec as asked, for an engine that takes none of llama.cpp's profiles, heads or placement."""
    extra = tuple(piece for one in args.engine_option for piece in one.split("=", 1))
    if args.draft.lower() not in ("", "none"):   # an engine's drafter is a name, never a head's file to find or pin
        args.spec, args.draft = args.draft, ""
    spec = replace(_asked_spec(args, model, extra), engine=args.engine)
    if str(spec.mmproj or "").lower() == projector.NONE:   # an engine is served text only when no projector is named
        spec = replace(spec, mmproj=None, vision=False)
    manager = manager_for()
    try:
        spec, said = fitted(spec)
    except (ServerFailed, ValueError) as exc:
        warn(f"error: {exc}")
        return 2
    if said:
        warn(said)
    if getattr(args, "preflight_only", False) or getattr(args, "escalate", False):
        warn(f"error: --preflight-only and --escalate are llama.cpp's; the {args.engine} engine takes neither")
        return 2
    return _lease(args, spec, manager, chosen="", profile=None)


def _planned(args: argparse.Namespace, spec: ServerSpec) -> ServerSpec | int:
    """``spec`` with the placement `poolhouse-serve plan` chooses for this machine, or the
    exit code when nothing fits. Placement flags given on the command line win."""
    if args.on_cpu or args.cpu_moe or args.n_cpu_moe is not None:
        warn("plan auto: a placement flag was given, so none is set")
        return spec
    if not Path(str(spec.model)).is_file():
        warn("plan auto: the model is not on disk yet, so there is no header to plan from")
        return spec
    try:
        plan, lines = plan_cli.auto_fields(
            str(spec.model), context=int(spec.context), parallel=int(spec.parallel),
            cache=(spec.cache_type_k, spec.cache_type_v))
    except plan_cli.Shortfall as no:
        for line in no.lines:
            warn(line)
        return 2
    for line in lines:
        warn(line)
    warm_thread = warm.start(spec.model, plan.host_in_ram or plan.fast_experts)
    if warm_thread is not None:
        warn("plan auto: reading the ranges the last run touched ahead in the background")
    return replace(spec, context=plan.context, **plan.spec_fields())


def _idle_seconds(args: argparse.Namespace) -> float:
    asked = str(getattr(args, "idle", "") or "")
    return float(parse_duration(asked)) if asked else float(limits_mod.read().idle_s or 0.0)


def _lease(args: argparse.Namespace, spec: ServerSpec, manager: object, *, chosen: str,
           profile: object | None) -> int:
    """``up``: ask the broker for a lease with this shape and hold it."""
    ask = args.model
    try:
        if not spec.engine:   # the IQ warning is about llama.cpp's kernels
            quant_guard.enforce(spec.model, gpu_layers=spec.n_gpu_layers,
                                asked=str(getattr(args, "iq", "") or ""), who="poolhouse-serve up")
        if not (getattr(args, "no_repin", False) or caller.marked()):
            guarded.pin_served(args.model, args.draft, "" if args.mmproj.lower() == projector.NONE else args.mmproj)
        weight = holding.check_fits(spec, ask=str(ask))
        held = holding.up(
            spec, manager=manager, say=warn,
            terms=holding.Terms(wait_s=float(args.patience), wait=bool(args.wait),
                                idle_s=_idle_seconds(args), port=int(args.port or 0),
                                weight=weight, reason=str(args.reason or "")))
    except holding.Refusal as no:
        for line in no.lines:
            warn(line)
        return 2
    except (ServerFailed, BinaryNotFound, OSError) as exc:
        warn(f"error: {exc}")
        return 3 if isinstance(exc, BlockedQuant) else 2

    told = ""
    kept = kvcache.effective(spec)
    if held.status == "ready":
        told = announce(args.root, replace(spec, port=held.port))
        if args.port and int(args.port) != held.port:
            warn(f"port {args.port} was only a request; the broker picked {held.port}")
    if args.json:
        say(json.dumps({"base_url": held.base_url, "port": held.port, "lease": held.id,
                        "status": held.status, "adopted": held.adopted,
                        "holder_pid": held.pid, "model": str(spec.model),
                        "context": spec.context, "parallel": spec.parallel,
                        "draft": str(spec.draft or ""),
                        "kv_cache": kept.said, "kv_notes": list(kept.notes),
                        "draft_cache_type": kept.draft_said,
                        "announced": told.startswith("announced")}, indent=2))
        return 0
    if held.status != "ready":
        say(f"queued lease {held.id} for {Path(str(spec.model)).name}")
        return 0
    say(f"{'adopted' if held.adopted else 'started'} {held.base_url} (lease {held.id}, "
        f"held by pid {held.pid}"
        + (f", {human_bytes(held.memory)}" if held.memory else "") + ")")
    if chosen:
        say(f"  with {chosen}")
    if profile is None:
        say("  no measured profile: served with the defaults the broker uses for this shape")
    if spec.draft:
        say(f"  guessing ahead with {str(spec.draft).rsplit('/', 1)[-1]}")
    say(f"  KV cache {kept.said}" + "".join(f"  ({note})" for note in kept.notes))
    if kept.draft_said:
        say(f"  the draft's own cache stored as {kept.draft_said}")
    if pictures := projector.said(spec, recorded_servers(lease_file()).get(held.port), adopted=held.adopted):
        say(f"  {pictures}")
    if spec.spec_type:
        say(f"  guessing ahead by {spec.spec_type}")
    for line in filter(None, (told, thinking.policy())):
        say(f"  {line}")
    return 0


def cmd_hold(args: argparse.Namespace) -> int:
    """``poolhouse-serve hold ID`` -- the process `up` starts to hold its lease (not typed by
    hand)."""
    stop = threading.Event()
    platform.on_quit(lambda *_: stop.set())
    return holding.run_holder(args.id, manager=manager_for(), stop=stop)


def preflight_report(spec: ServerSpec, *, manager: ServerManager) -> Any:
    """Every check a load would run, without starting or adopting anything."""
    if is_mlx(spec.model):
        return report_for(spec, limit_bytes=hub.room())
    binary = manager.backend.binary
    # a draft named by hf: file is fetched and served by path, exactly as start() does
    seen = projector.chosen(spec)
    if seen.note:
        warn(seen.note)
    return preflight.Preflight(LlamaServerBackend.resolved_draft(seen.spec), binary=binary,
                               limit_bytes=hub.room())


OPTIONS_DOWN = [
    flag("target", nargs="?", default="", metavar="MODEL_OR_PORT_OR_LEASE",
         help="what to free: a lease id, a port, or part of a model name; nothing named frees every "
              "server of this machine. Every lease on the server is ended, whoever holds it and "
              "whether or not its holder still runs, and the server stops. An agent's `down` leaves a "
              "server whose holder still runs, and says who"),
    option("port", default=0, help="a port, as an alternative to the positional"),
    flag("--orphans", action="store_true",
         help="instead of a port: stop every recorded server whose leasing process has "
              "gone, and nothing else"),
    flag("--root", default=None,
         help="the fleet root to withdraw it from (default: traind under the state root)"),
]


def cmd_down(args: argparse.Namespace) -> int:
    if getattr(args, "orphans", False):
        found = freeing.orphans(root=args.root)
        if not found:
            say("no orphaned server on record.")
            return 0
        for stopped, said in found:
            if said:
                warn(said)
            if stopped.still_running:
                warn(f"error: {stopped.base_url} is still running (pid {stopped.pid}): it did not end when it was stopped")
                continue
            say(f"stopped {stopped.base_url} (pid {stopped.pid}), orphaned by pid "
                f"{stopped.owner_pid}")
        return int(any(stopped.still_running for stopped, _said in found))

    which = str(getattr(args, "target", "") or (args.port or ""))
    freed = freeing.free(which, root=args.root, manager=manager_for())
    if not freed:
        say(f"no lease held for {which}; `poolhouse-serve status` lists them" if which else "no model server is held on this machine")
        return int(bool(which))
    for one in freed:
        for line in one.lines:
            say(line)
        for line in one.warnings:
            warn(line)
    return max(one.code for one in freed)


OPTIONS_ESCALATE = [
    option("port", default=DEFAULT_PORT,
           help=f"port of the server to grow (default: {DEFAULT_PORT})"),
    flag("--add", type=int, default=1, metavar="N",
         help="how many more slots to ask for (default: 1)"),
    flag("--slot-save-path", default="", metavar="PATH",
         help="where the running server saves slots, if it was not started through 'up "
              "--escalate' (default: this manager's own)"),
    option("timeout",
           help="seconds to wait for the relaunch to load (default: scales with the "
                "weights on disk)"),
    flag("--room", default="", metavar="SIZE",
         help="judge the grow-vs-split decision against this much room (e.g. 24G) "
              "instead of what this machine actually has"),
    option("json", help="print one JSON object instead of the human lines"),
]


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
    current = ServerSpec(model=params.model, port=port,
                         context=int(params.n_ctx) * int(params.total_slots),
                         parallel=int(params.total_slots),
                         slot_save_path=slot_save_path or str(default_slot_save_path()))
    return manager.broker.escalate(current, Growth(max(1, int(add)), fit.parse_room(room) if room else None, timeout),
                                   Caller(on_event=on_event))


def cmd_escalate(args: argparse.Namespace) -> int:
    """``poolhouse-serve escalate`` -- grow a running server's slots in place."""
    try:
        info = escalate(args.port, add=args.add,
                        room=str(getattr(args, "room", "") or ""),
                        timeout=args.timeout,
                        slot_save_path=str(getattr(args, "slot_save_path", "") or ""),
                        on_event=_print_event)
    except (Refused, ServerFailed, ValueError) as exc:
        warn(f"error: {exc}")
        return 2

    if args.json:
        say(json.dumps({"base_url": info.base_url, "port": info.port, "pid": info.pid}))
        return 0
    say(f"port {args.port}: now at {info.base_url}" + (f" (pid {info.pid})" if info.pid else ""))
    return 0


OPTIONS_BUILD = [
    flag("--from", dest="source_kind", default="", choices=["source", "release"],
         help="'source' compiles the verified commit with cmake, 'release' downloads the "
              "verified GitHub release's asset for this machine. Default: source when a "
              "compiler is on PATH, release otherwise"),
    flag("--commit", default="", metavar="SHA",
         help="build this commit instead of the newest one the llama.cpp patches are "
              "verified against (--from source only)"),
    flag("--upstream-head", action="store_true",
         help="take upstream's newest instead of the verified version: master's tip from "
              "source (the patches may not apply to it), or the newest release, held only "
              "to the digests GitHub reports"),
    flag("--threads", type=int, default=0, metavar="N",
         help="build threads (default: every core)"),
    flag("--source", default="", metavar="DIR",
         help="reuse a checkout here instead of cloning/updating the managed one"),
    flag("--force", action="store_true",
         help="rebuild or redownload even if this commit/release is already installed"),
    flag("--check", action="store_true",
         help="report the installed build's commit, age and architectures -- builds "
              "nothing"),
    flag("--rollback", action="store_true",
         help="point 'current' back at the previous verified build"),
    flag("--persist", action="store_true",
         help="install a weekly refresh (a LaunchAgent on macOS, a Scheduled Task on "
              "Windows) that reruns this on its own"),
    flag("--adopt", default="", metavar="DIR",
         help="register a flat build directory that already exists -- a hand-built "
              "binary, or a release zip unpacked by hand -- as a managed build, verify "
              "it, and switch to it now, without compiling or downloading anything"),
    flag("--repo", default="", metavar="OWNER/REPO",
         help="build a fork instead of ggml-org/llama.cpp's own master -- combine with "
              "--name to keep it beside 'current' instead of replacing it, e.g. --repo "
              "unslothai/llama.cpp --name unsloth"),
    flag("--ref", default="", metavar="TAG_OR_BRANCH_OR_SHA",
         help="the fork's ref to build (--from source, with --repo; default: its "
              "default branch's tip)"),
    flag("--tag", default="", metavar="TAG",
         help="the fork's release tag to download (--from release, with --repo; "
              "default: the newest release with a matching asset)"),
    flag("--name", default="", metavar="NAME",
         help="keep this build at ~/.poolhouse/llama.cpp/named/NAME instead of replacing "
              "'current' -- requires --repo. Select it with 'poolhouse-serve up --build "
              "NAME' or $POOLHOUSE_LLAMA_BUILD=NAME"),
    flag("--list", action="store_true",
         help="show 'current' and every named build, with commit, age and repo -- "
              "builds nothing"),
]


def cmd_build(args: argparse.Namespace) -> int:
    return build.cmd_build(args)
