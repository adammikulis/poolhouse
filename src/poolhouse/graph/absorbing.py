"""An incoming graph reconciled against what a store already holds, on the way in, and
handed back with its ids rewritten.

Every writer of learned knowledge calls this before it upserts -- the ingest's fold, a
community extraction, a conversation kept in the graph -- because the same concepts come
back as more is read. The whole-store pass (`poolhouse.graph.tidy`) is for what was written
before it existed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from poolhouse.graph.hygiene import (
    NEVER_FOLDED,
    SOURCE_LINKS,
    Report,
    hidden,
    kept_spans,
    union,
)
from poolhouse.graph.merging import fold_node
from poolhouse.graph.names import kin, near, same_name
from poolhouse.graph.store import GraphStore
from poolhouse.graph.verdicts import (
    decisions_in,
    keep_decision,
    keep_merges,
    merges_in,
    now,
    pair_key,
)

__all__ = ["absorb"]


@dataclass
class _AbsorbState:
    """The state the steps of one absorb run share."""

    store: Any
    graph: Mapping[str, Any]
    judge: Any
    sources: Callable[[str], str] | None
    report: Report
    note: Callable[[str], None]
    incoming: list[dict[str, Any]] = field(init=False)
    by_key: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict, init=False)
    by_length: dict[str, dict[int, list[str]]] = field(default_factory=dict, init=False)
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    decisions: dict[str, Any] = field(default_factory=dict, init=False)
    merges: dict[str, Any] = field(default_factory=dict, init=False)
    landed: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    carried: dict[str, str] = field(default_factory=dict, init=False)
    original: Any = None
    mapping: dict[str, str] = field(default_factory=dict, init=False)
    out: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    edged: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict, init=False)
    rewired: dict[str, int] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.incoming = [dict(node) for node in (self.graph.get("nodes") or ())]


def absorb(store: Any, graph: Mapping[str, Any], *, judge: Any = None,
           sources: Callable[[str], str] | None = None,
           log: Callable[[str], None] | None = None) -> Report:
    """Reconcile an incoming ``{nodes, edges}`` graph against what a store already holds,
    on the way in, and return it with its ids rewritten (``report.graph``).

    Every writer of learned knowledge calls this before it upserts -- the ingest's fold, a
    community extraction, a conversation kept in the graph -- because the same concepts come
    back as more is read. The whole-store pass (`tidy`) is for what was written before it
    existed.

    An incoming node whose name is an existing node's under case, spacing and hyphens
    (`same_name`), or its plural, is rewritten onto that node and its edges with it. A close
    spelling goes to ``judge``, with the incoming node's own passage (``attrs.passage``, or
    ``sources`` over its provenance) beside the existing node's: ``same`` rewrites it onto
    the existing node, ``different`` is written to ``tidy:decisions`` and the node stays new,
    ``unsure`` stays new and is reported. Every name landed on an existing node is written
    to `MERGES`. Nothing else in the store is written; a read-only store gets neither.
    """
    if isinstance(store, (str, Path)):
        with GraphStore(store, read_only=judge is None) as opened:
            return absorb(opened, graph, judge=judge, sources=sources, log=log)

    report = Report(dry_run=True)
    say = log or (lambda _line: None)

    def note(line: str) -> None:
        report.lines.append(line)
        say(line)

    state = _AbsorbState(
        store=store,
        graph=graph,
        judge=judge,
        sources=sources,
        report=report,
        note=note,
    )

    _index_store(state)
    _read_verdicts(state)
    _wire_sources(state)

    try:
        _map_nodes(state)
    finally:
        _restore_sources(state)

    _rewrite_graph(state)
    _write_merges(state)

    note(report.absorbed())
    return report


def _index_store(state: _AbsorbState) -> None:
    """Indexes of the nodes the store holds by kind, name and length."""
    for node in state.store.nodes():
        kind = str(node.get("kind") or "")
        if hidden(node) or kind in NEVER_FOLDED:
            continue
        key = same_name(node.get("label"))
        state.by_id[str(node["id"])] = node
        if key not in state.by_key.setdefault(kind, {}):
            state.by_key[kind][key] = node
            state.by_length.setdefault(kind, {}).setdefault(len(key), []).append(key)


def _read_verdicts(state: _AbsorbState) -> None:
    """The decisions and merges read from the store."""
    state.decisions = decisions_in(state.store)
    state.merges = merges_in(state.store)


def _wire_sources(state: _AbsorbState) -> None:
    """Wires the judge's ``sources`` to the carried texts and the originals."""
    state.original = getattr(state.judge, "sources", None)
    if state.judge is None:
        return

    def _text(unit: str) -> str:
        if unit in state.carried:
            return state.carried[unit]
        if state.sources is not None:
            text = state.sources(unit)
            if text:
                return text
        return state.original(unit) if state.original is not None else ""

    state.judge.sources = _text


def _restore_sources(state: _AbsorbState) -> None:
    """Restores the judge's original ``sources``."""
    if state.judge is not None:
        state.judge.sources = state.original


def _map_nodes(state: _AbsorbState) -> None:
    """Maps each incoming node onto an existing one by the same name, a plural or a
    judge's verdict."""
    for node in state.incoming:
        kind = str(node.get("kind") or "")
        same_kind = state.by_key.get(kind)
        if hidden(node) or kind in NEVER_FOLDED or not same_kind:
            continue
        node_id = str(node.get("id") or "")
        key = same_name(node.get("label"))
        found = same_kind.get(key)
        if found is not None and str(found["id"]) == node_id:
            continue
        how = "the same name"
        if found is None:
            for other_name in kin(key):
                found = same_kind.get(other_name)
                if found is not None:
                    how = "a plural"
                    break
        if found is not None:
            _land(state, node, node_id, found, how)
            continue
        _judge_close_spellings(state, node, node_id, kind, key, same_kind)


def _land(state: _AbsorbState, node: dict[str, Any], node_id: str,
          found: dict[str, Any], how: str) -> None:
    state.mapping[node_id] = str(found["id"])
    state.landed[node_id] = dict(found)
    if how == "the same name":
        state.report.mapped_same_name += 1
    else:
        state.report.mapped_plural += 1
    state.note(
        f"absorb: {node.get('label')!r} is {found['label']!r}, already held ({how})"
    )


def _judge_close_spellings(
    state: _AbsorbState,
    node: dict[str, Any],
    node_id: str,
    kind: str,
    key: str,
    same_kind: dict[str, dict[str, Any]],
) -> None:
    for other_key in near(state.by_length.get(kind) or {}, key):
        other = same_kind[other_key]
        if str(other["id"]) == node_id:
            continue
        pair = pair_key(node_id, str(other["id"]))
        verdict = "unsure"
        answer: Mapping[str, Any] = state.decisions["pairs"].get(pair) or {}
        if answer:
            verdict = str(answer.get("verdict") or "unsure")
        elif state.judge is not None:
            state.carried.clear()
            asked = dict(node)
            passage = (node.get("attrs") or {}).get("passage")
            if passage:
                state.carried[f"incoming:{node_id}"] = str(passage)
                asked["provenance"] = [
                    f"incoming:{node_id}",
                    *(node.get("provenance") or ()),
                ]
            answer = state.judge.decide(asked, other)
            verdict = str(answer.get("verdict") or "unsure")
            keep_decision(
                state.store,
                state.decisions,
                "pairs",
                pair,
                {
                    **answer,
                    "a": node_id,
                    "b": str(other["id"]),
                    "kind": kind,
                    "a_label": str(node.get("label") or ""),
                    "b_label": str(other.get("label") or ""),
                    "model": getattr(state.judge, "model", ""),
                    "when": now(),
                    "absorbed": True,
                },
            )
        if verdict == "same":
            state.mapping[node_id] = str(other["id"])
            state.landed[node_id] = dict(other)
            state.report.judged_same += 1
            state.note(
                f"absorb: {node.get('label')!r} judged the same as "
                f"{other['label']!r} -- {answer.get('why', '')}"
            )
            break
        if verdict == "different":
            state.report.judged_different += 1
            state.note(
                f"absorb: {node.get('label')!r} judged different from "
                f"{other['label']!r} -- {answer.get('why', '')}"
            )
            continue
        state.report.left_possible += 1
        state.report.possible.append(
            (str(node.get("label") or ""), str(other.get("label") or ""))
        )
        state.note(
            f"absorb: {node.get('label')!r} ~ {other['label']!r} -- a spelling apart, "
            "left as a new node"
        )


def _rewrite_graph(state: _AbsorbState) -> None:
    """Rewrites the incoming nodes and edges onto the mapped ids."""
    for node in state.incoming:
        node_id = str(node.get("id") or "")
        final = state.mapping.get(node_id, node_id)
        if final in state.out:
            state.out[final] = fold_node(state.out[final], node)
        elif final != node_id:
            state.out[final] = fold_node(state.by_id[final], node)
        else:
            state.out[final] = node

    for edge in (state.graph.get("edges") or ()):
        for end in {
            str(edge.get("source") or ""),
            str(edge.get("target") or ""),
        } & state.landed.keys():
            state.rewired[end] = state.rewired.get(end, 0) + 1
        source = state.mapping.get(
            str(edge.get("source") or ""), str(edge.get("source") or "")
        )
        target = state.mapping.get(
            str(edge.get("target") or ""), str(edge.get("target") or "")
        )
        rel = str(edge.get("rel") or "")
        if source == target and rel not in SOURCE_LINKS:
            continue
        merged = {**edge, "source": source, "target": target}
        already = state.edged.get((source, rel, target))
        if already is not None:
            merged["weight"] = (
                int(already.get("weight") or 0) + int(edge.get("weight") or 0)
            )
            merged["provenance"] = union(
                already.get("provenance"), edge.get("provenance")
            )
            kept_spans(merged, already, edge)
        state.edged[(source, rel, target)] = merged

    state.report.graph = {
        **{k: v for k, v in state.graph.items() if k not in ("nodes", "edges")},
        "nodes": list(state.out.values()),
        "edges": list(state.edged.values()),
    }
    state.report.mapping = dict(state.mapping)


def _write_merges(state: _AbsorbState) -> None:
    """Writes the merges and records the report lines."""
    by_incoming = {str(n.get("id") or ""): n for n in state.incoming}
    keep_merges(
        state.store,
        state.merges,
        [
            {
                "kept": str(found["id"]),
                "kept_label": str(found.get("label") or ""),
                "gone": node_id,
                "gone_label": str(by_incoming[node_id].get("label") or ""),
                "kind": str(found.get("kind") or ""),
                "edges_moved": state.rewired.get(node_id, 0),
                "kept_from": list(found.get("provenance") or ()),
                "gone_from": list(
                    by_incoming[node_id].get("provenance") or ()
                ),
                "at": now(),
            }
            for node_id, found in state.landed.items()
        ],
    )
