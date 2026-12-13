"""What ``python -m poolhouse.bench`` does, as functions that take values and return them.

The `Config` a ``--serve``'d model is measured in (`measured_run`, `swept`,
`serving_fields`), the store a graph is prepared in (`prepare`), what a store holds for
`show` to print (`kept_for`), and the jobs a ``sweep --fleet`` spreads over the members
(`fleet_planned`, `fleet_measure`). `poolhouse.bench.run` parses and prints;
`Refused` carries what a command says when it will not act.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The package is the namespace the tests patch -- `bench.drafted_by()` --
# so anything patchable is looked up there at call time, never bound here at import.
from poolhouse import bench, lock
from poolhouse.bench.askings import sampling_from
from poolhouse.bench.counting import PER_QUESTION
from poolhouse.bench.member_runs import gather
from poolhouse.bench.record import of
from poolhouse.bench.score import derived
from poolhouse.bench.show import NOT_ANSWERING
from poolhouse.fleet import measuring, roster, sweeps
from poolhouse.log import say, warn
from poolhouse.serve.serving import Config, Serving

__all__ = ["Fleeted", "Kept", "Refused", "fleet_measure", "fleet_planned",
           "kept_for", "measured_run", "newest", "prepare", "serving_fields",
           "summarised", "swept"]


class Refused(Exception):
    """A command that will not act: the lines to say first, and the error that stopped it."""

    def __init__(self, error: str, *said: str) -> None:
        super().__init__(error)
        self.error = error
        self.said = tuple(said)


@dataclass(frozen=True, slots=True)
class Kept:
    """What a runs store holds for `show`: every run, and the three kinds it tables apart.

    ``answering`` and ``speed`` are narrowed to ``--last`` and ``--since``; ``everything``
    and ``extracted`` are the store as it stands.
    """

    everything: list[dict[str, Any]] = field(default_factory=list)
    answering: list[dict[str, Any]] = field(default_factory=list)
    extracted: list[dict[str, Any]] = field(default_factory=list)
    speed: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Fleeted:
    """The jobs a ``sweep --fleet`` would dispatch, one `fleet.measuring.BenchRequest` per member, and
    the plan lines that say where each model goes."""

    jobs: dict[Any, Any] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    unplaced: list[tuple[str, str]] = field(default_factory=list)


def newest(kept: list[dict[str, Any]], *, last: int = 0, since: str = "") -> list[dict[str, Any]]:
    """``kept`` narrowed to what was kept at or after ``since`` and then to the newest
    ``last`` -- the two ways `show` is asked for what just happened."""
    rows = [r for r in kept if not since or str(r.get("at", "")) >= since]
    if last:
        rows = sorted(rows, key=lambda r: str(r.get("at", "")))[-last:]
    return rows


def kept_for(store: str | Path, *, last: int = 0, since: str = "") -> Kept:
    """What ``store`` holds, split into the tables `show` prints: the answering runs, the
    extractions and the speed grids."""
    from poolhouse.bench import extract as bench_extract, speed as bench_speed

    everything = bench.runs(store) if Path(store).expanduser().exists() else []
    answering = [r for r in everything if r.get("kind") not in NOT_ANSWERING]
    return Kept(everything=everything,
                answering=newest(answering, last=last, since=since),
                extracted=bench_extract.only(everything),
                speed=newest(bench_speed.only(everything), last=last, since=since))


def summarised(kept: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One record per run with what the table shows -- what was served, how it was asked,
    what it scored and what it cost -- and none of the per-question rows."""
    out = []
    for one in kept:
        got = of(one)
        out.append({"label": got.label, "at": got.at, "key": got.key, "kind": got.kind,
                    "workload": got.workload, "model": got.model, "build": got.build,
                    "head": got.head, "head_ahead": got.head_ahead,
                    "context": got.context, "slots": got.slots,
                    "cache_type": got.cache_type, "reasoning_budget": got.reasoning_budget,
                    "graph": got.graph, "finder": got.finder,
                    "asking": dict(got.asking or {}), "sampling": dict(got.sampling),
                    "host": got.host, "commit": got.commit, "seconds": got.seconds,
                    "questions": len(got.rows), **derived(one)})
    return out


def prepare(store: str | Path, graph: Mapping[str, Any], *, embed_url: str = "",
            embed_model: str = "") -> dict[str, Any]:
    """Write ``graph`` into ``store`` with its word index, and embed it when ``embed_url``
    says where; the nodes, edges and vectors written."""
    from poolhouse.graph.rebuild import replace
    from poolhouse.ingest.embed import embed_store

    counted = dict(replace(str(store), dict(graph)))     # writing builds the word index
    counted["embedded"] = (embed_store(str(store), base_url=embed_url,
                                       model=embed_model or "embed", log=print)
                           if embed_url else None)
    return counted


def measured_run(args: Any, model: str, head: str, heads: Sequence[str], n: int) -> Any:
    """The `Config` the model's profile measured best in, or None with --no-profile or no
    record. Reports the settings it took.

    The head is left out when ``--serve-draft`` named one for this model, since a flag
    beats a record; everything else the record says is on the run, and the sweep's own
    flags are laid over it by `Config.over` afterwards.
    """
    if not getattr(args, "profile", True):
        return None
    try:
        from poolhouse.serve.profile import profile_for
    except ImportError:
        return None
    found = profile_for(str(model))
    if found is None:
        return None
    config = found.config(port=int(getattr(args, "serve_port", 8099) or 8099),
                    slots=int(getattr(args, "parallel", 1) or 1))
    serving = config.serving
    said: dict[str, Any] = {}
    if n >= len(heads) and serving.draft:
        said["draft"] = str(serving.draft)
    if serving.build:
        said["build"] = serving.build
    if serving.cache_type:
        said["cache_type"] = serving.cache_type
    if serving.reasoning_budget is not None:
        said["reasoning_budget"] = int(serving.reasoning_budget)
    if serving.draft_n_max:
        said["draft_n_max"] = int(serving.draft_n_max)
    rest = {k: v for k, v in (("extra_args", tuple(serving.extra_args)),
                              ("mmproj", serving.mmproj)) if v}
    asking = config.asking.said()
    say("    scored best with: " + ", ".join(f"{k}={v}" for k, v in said.items())
        + (f"; also {rest}" if rest else "")
        + (f"; asking {asking}" if asking else ""))
    return config


def swept(args: Any, model: str, measured: Any, *, context: int, head: str | None) -> Any:
    """The `Config` one ``--serve``'d model is measured in: what a record measured, with this
    sweep's own flags laid over it; the caller lays its port over the result.

    ``context`` is the total across the slots, which is what ``-c`` takes; a `Serving`
    holds it as every slot's share.

    ``head`` is what ``--serve-draft`` named for this model -- ``""`` for the bare model it
    asked for outright -- and None when it named nothing, which is where a record's own
    head stands.
    """
    slots = max(1, int(getattr(args, "parallel", 1) or 1))
    config = measured if measured is not None else Config(serving=Serving(model=str(model)))
    config = config.over(model=str(model), slots=slots,
                   slot_context=max(1, int(context) // slots),
                   timeout=float(getattr(args, "per_question", PER_QUESTION)),
                   terse=bool(getattr(args, "terse", False)),
                   **sampling_from(args))
    if head is not None:
        # a head named on the command line beats the one a record measured, and its method
        # is read off its own name rather than kept from the record's
        config = bench.drafted_by(config, head)
    if getattr(args, "no_draft", False):
        # the profile's serving minus its head: what the head is worth is this run against
        # the drafted one, two labels apart
        config = bench.drafted_by(config, "")
    if getattr(args, "serve_kv", ""):
        config = config.over(cache_type=str(args.serve_kv))
    if getattr(args, "serve_kv_unified", None) is not None:
        config = config.over(kv_unified=bool(args.serve_kv_unified))
    if getattr(args, "reasoning_budget", None) is not None:
        config = config.over(reasoning_budget=int(args.reasoning_budget))
    length = getattr(args, "n_max", None)
    if isinstance(length, int) and length:
        # `drafts` takes a list of them, one served configuration each, put on its own arm
        # there; a sweep takes one number for the whole run
        config = config.over(draft_n_max=length)
    return config.over(**serving_fields(args))


def serving_fields(args: Any) -> dict[str, Any]:
    """The ServerSpec fields a sweep's --serve-* flags name, and nothing when none do."""
    out: dict[str, Any] = {}
    raw = list(getattr(args, "serve_arg", []) or [])
    if raw:
        out["extra_args"] = tuple(raw)
    if getattr(args, "serve_mlock", False):
        out["mlock"] = True
    if getattr(args, "serve_no_flash_attn", False):
        out["flash_attn"] = False
    mmproj = str(getattr(args, "serve_mmproj", "") or "")
    if mmproj:
        out["mmproj"] = mmproj
    return out


# The flags `sweep --fleet` takes off the line before handing it to a member: what is about
# this machine's session, not about the measuring -- a member keeps its own runs in its own
# store, under its own detached process, so `--kept`, like `--detach` and `--no-queue`,
# is never on a job's argv (`fleet.measuring.BenchRequest` refuses it).
_NOT_FOR_A_MEMBER = ("--fleet", "--detach", "--no-queue")
_NOT_FOR_A_MEMBER_VALUED = ("--members", "--serve", "--serve-draft", "--kept",
                          *measuring.SHIPPED)


def _stripped(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """``argv`` minus what a member never sees -- ``--fleet``, ``--detach``, ``--no-queue``,
    every ``--members``, ``--serve``, ``--serve-draft``, ``--kept`` and `measuring.SHIPPED`
    flag -- and the ``--serve-draft`` values it carried, in the order they were given."""
    rest: list[str] = []
    skip = False
    for word in argv:
        if skip:
            skip = False
            continue
        if word in _NOT_FOR_A_MEMBER:
            continue
        flag, sep, _value = word.partition("=")
        if flag in _NOT_FOR_A_MEMBER_VALUED:
            if not sep:
                skip = True
            continue
        rest.append(word)
    return rest, list(_values_of(argv, "--serve-draft"))


def _shipped(argv: Sequence[str]) -> dict[str, str]:
    """The text of each file a `measuring.SHIPPED` flag names on ``argv``, by flag; a flag
    given empty is left out. `Refused` for a file this machine cannot read."""
    out: dict[str, str] = {}
    for flag in measuring.SHIPPED:
        named = [v for v in _values_of(argv, flag) if v]
        if not named:
            continue
        where = Path(named[-1]).expanduser()
        try:
            out[flag] = where.read_text(encoding="utf-8")
        except OSError as exc:
            raise Refused(f"error: {flag} {where}: {exc}") from None
    return out


def _values_of(argv: Sequence[str], flag: str) -> list[str]:
    """Every value ``flag`` was given on ``argv``, ``--flag V`` and ``--flag=V`` alike."""
    out: list[str] = []
    words = list(argv)
    for n, word in enumerate(words):
        if word == flag and n + 1 < len(words):
            out.append(words[n + 1])
        elif word.startswith(flag + "="):
            out.append(word.partition("=")[2])
    return out


def _discovered(members: Sequence[str]) -> dict[str, Any]:
    """Every compute device of the pool this machine's node lists, by name, narrowed to ``members`` when named.

    `Refused` when a name in ``members`` answered to no daemon, or when no device answered
    at all.
    """
    try:
        rows = roster.members()
    except PermissionError as exc:
        raise Refused(f"error: {exc}") from exc
    found = {str(row["name"]): roster.client_for(row) for row in rows}
    clients = {name: client for name, client in found.items() if client is not None}
    if members:
        wanted = {str(p) for p in members}
        named = {name: client for name, client in clients.items() if name in wanted}
        absent = sorted(wanted - set(named))
        if absent:
            raise Refused(f"error: --members named {', '.join(absent)}, which no daemon on "
                          f"this pool answered to"
                          + (f" (found: {', '.join(sorted(clients))})" if clients else ""))
        clients = named
    if not clients:
        raise Refused("error: no pool device answered; is another member running the poolhouse daemon "
                      "('poolhouse-pool members' lists the pool)?")
    return clients


def fleet_planned(argv: Sequence[str], models: Sequence[str], *,
                  members: Sequence[str] = ()) -> Fleeted:
    """The fleet's plan for ``models``, and the jobs it dispatches.

    Members are the devices this machine's node lists (`poolhouse.fleet.roster.members`, turned into
    `remote.Member` clients by `poolhouse.fleet.roster.client_for`), narrowed to
    ``members`` by name when given. `poolhouse.fleet.sweeps.plan` then places each model,
    largest first, and `poolhouse.fleet.measuring.jobs_from` turns the placement into one
    `BenchRequest` per member. A member on another commit is refused before anything is dispatched.
    """
    if not models:
        raise Refused("error: --fleet spreads --serve models over the fleet; pass --serve "
                      "MODEL for each")
    stores = [v for v in _values_of(argv, "--store") if v]
    if stores:
        raise Refused(f"error: --store {stores[-1]} is a graph store on this machine, and a "
                      f"member cannot read it; each member uses the store its own 'python -m poolhouse.bench "
                      f"prepare' built, or none with --store ''")
    mine = measuring.installed_commit()
    if not mine:
        raise Refused("error: --fleet cannot identify the installed poolhouse code")
    clients = _discovered(members)
    ordered = sorted(clients.items())
    by_member = {member: name for name, member in ordered}
    planned = sweeps.plan(models, [client for _, client in ordered])
    lines = [f"plan: {len(models)} model(s) on commit {mine} over "
             + ", ".join(name for name, _ in ordered)]
    mismatched: list[str] = []
    for member, assigned in planned.items():
        if not assigned:
            continue
        name = by_member.get(member, getattr(member, "name", str(member)))
        theirs = str(sweeps._health_of(member).get("bench_commit") or "")
        for model in assigned:
            lines.append(f"  {model} -> {name}" + (f" ({theirs})" if theirs else ""))
        if theirs and not measuring.same_commit(mine, theirs):
            mismatched.append(f"{name} is on commit {theirs}, this checkout is on {mine}")
    for model, why in planned.unplaced:
        lines.append(f"  {model} -> unplaced: {why}")
    if mismatched:
        raise Refused("error: " + "; ".join(mismatched) + "; a member measuring other code "
                      "is refused, and its daemon would refuse too", *lines)
    rest, heads = _stripped(argv)
    drafts = {model: heads[n] for n, model in enumerate(models) if n < len(heads)}
    base = measuring.BenchRequest(argv=tuple(rest), models=(), commit=mine, files=_shipped(argv))
    jobs = measuring.jobs_from(planned, base, drafts=drafts)
    return Fleeted(jobs=jobs, lines=lines, unplaced=list(planned.unplaced))


def fleet_measure(jobs: Mapping[Any, Any], *, into: str | Path) -> None:
    """Dispatch ``jobs`` (one per member) over the fleet, wait for them, and gather their
    runs into ``into`` under this machine's measuring lock."""
    handles = sweeps.dispatch(dict(jobs))
    sweeps.wait(handles)
    with lock.only_one(bench.home_dir() / "measuring.lock", announce=warn):
        gather(handles, into=into)
