"""A server spec that names no context gets `BASELINE` tokens shared by its slots, or as many as this machine holds safely.

`ServerSpec.context` of 0 means "fit": every entry that leases a server (`poolhouse-serve up`,
`serve()`, `public.up`, the broker's `lease`) answers it here, before anything reads the
number, so no caller carries a context of its own. A context given is never touched.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from poolhouse.hub import installed_for
from poolhouse.hub.probe import MachineMemory
from poolhouse.serve import engines, estimate as est, kvcache, mlxfit, projector
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.mlxref import is_mlx
from poolhouse.serve.suggest import Suggestion, largest_fit, largest_text_fit
from poolhouse.units import human_bytes

__all__ = ["BASELINE", "SESSION_MOST", "SHARED_SLOTS", "fit_note", "fitted", "reusing_installed"]

BASELINE = 1 << 20
"""Tokens a server holds across all its slots when the machine and the model allow it."""
SESSION_MOST = BASELINE // 2
"""The most one slot is given: a session past this loses speed."""
SHARED_SLOTS = 8
"""The slots that draw on one server's shared cache."""


def reusing_installed(spec: ServerSpec) -> ServerSpec:
    """``spec`` with each ``hf:owner/repo/file`` model, projector and draft that is already
    installed -- from the Hub cache, llama.cpp's cache, LM Studio or Ollama -- replaced by
    the file, so it is not downloaded again."""
    changes: dict[str, str] = {}
    for field in ("model", "mmproj", "draft"):
        value = getattr(spec, field)
        found = installed_for(value) if isinstance(value, str) and value.startswith("hf:") else None
        if found:
            changes[field] = str(found.path)
    return replace(spec, **changes) if changes else spec


def fitted(spec: ServerSpec, machine: MachineMemory | None = None) -> tuple[ServerSpec, str]:
    """``spec`` with its context answered, and one line saying how (empty when it was given).

    llama-server gets one shared cache of `BASELINE` tokens, less where the machine holds less, that `SHARED_SLOTS`
    slots draw on, no slot past `SESSION_MOST` or the model's window, at the KV cache type the spec names. No number stands in for one that
    cannot be fitted: a model with no readable window (a GGUF header with no
    ``context_length``, an MLX config with no ``max_position_embeddings``, a model not yet
    fetched whose Hub config cannot be read) raises ValueError naming what is missing, and the
    caller passes a context. An MLX model is fitted from its config.json (`serve.mlxfit`).
    """
    if int(spec.context) > 0:
        return spec, ""
    if spec.engine and (answered := engines.named(spec.engine).fit(spec)) is not None:
        return answered
    slots = max(1, int(spec.parallel or 1))
    kv = f"{spec.cache_type_k or est.DEFAULT_KV}/{spec.cache_type_v or est.DEFAULT_KV}"
    if is_mlx(spec.model):
        got = mlxfit.largest_fit(spec.model, machine, slots=slots, bits=kvcache.effective(spec).bits)
        total = min(got.context * slots, BASELINE, SESSION_MOST * slots)
        return replace(spec, context=total), fit_note(got, slots)
    path = Path(str(spec.model))
    if not path.is_file():
        raise ValueError(f"no context to fit for {path.name}: it is not a GGUF file on this machine, so its window "
                         "is not known until it is fetched (`poolhouse-models pull`); pass a context")
    head = str(spec.draft or "")
    fit = largest_fit if projector.counted(spec) else largest_text_fit
    draft = head if Path(head).is_file() else ""
    got = fit(path, machine, slots=slots, kv=kv, draft=draft)
    # A tree is guessed one conversation at a time, an embedding or reranking server holds no conversations, and a
    # spec that shapes its own slots is left to it.
    if spec.spec_tree or spec.embedding or spec.reranking or spec.kv_unified is False or spec.context_per_slot:
        total = min(got.context * slots, BASELINE, SESSION_MOST * slots)
        return replace(spec, context=total), fit_note(got, slots)
    return _shared(spec, got.context, slots, lambda n: fit(path, machine, slots=n, kv=kv, draft=draft).context)


def _shared(spec: ServerSpec, alone: int, asked: int, fits: Callable[[int], int]) -> tuple[ServerSpec, str]:
    """``spec`` with one KV cache of up to `BASELINE` tokens that `SHARED_SLOTS` slots draw on, no slot over
    `SESSION_MOST`. ``alone`` is what one slot holds, and ``fits(n)`` what each of ``n`` slots holds together."""
    opened = max(asked, SHARED_SLOTS)
    needed = min(opened, -(-BASELINE // alone))
    pool = min(BASELINE, alone if needed <= 1 else fits(needed) * needed)
    each = min(alone, SESSION_MOST, pool)
    shaped = replace(spec, context=pool, context_per_slot=each, kv_unified=True, parallel=opened,
                     spare_slots=opened - asked)
    return shaped, (f"context {pool:,} tokens shared by {opened} slots, up to {each:,} a session: "
                    "this machine holds it")


def fit_note(got: Suggestion, slots: int = 1) -> str:
    """The line that says what a fit chose: tokens a slot, the memory it needs, the rating."""
    per = f"{got.context:,} tokens a slot"
    each = f" x {slots} slots" if slots > 1 else ""
    return (f"context {per}{each}, needs {human_bytes(got.estimate.total_bytes)} "
            f"({got.verdict}): " + got.reasons[0])
