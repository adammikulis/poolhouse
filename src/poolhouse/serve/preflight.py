"""What must be true about a model before any process is started for it.

A benchmark that loads five models, some 87G, pays for every one of these mistakes at the
far end of a load rather than the start of one: an architecture the build does not read, a
flag a release renamed, a draft head that starts downloading inside the timed window, a
shard left behind by an interrupted pull. Each of those costs minutes to find out the slow
way and a fraction of a second to find out here -- a GGUF header is a few hundred bytes read
off the front of the file, never the tensors that make up the rest of it.

``Preflight`` runs every check and hands back one ``Report``; ``LlamaServerBackend.start``
raises before ``Popen`` when it fails.
"""

from __future__ import annotations

import logging
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from poolhouse import home
from poolhouse.hub.modelfile import scan_gguf
from poolhouse.serve import kvcache
from poolhouse.serve.tensors import MTP_SPEC_TYPE, embeds_head, resident_bytes, shard_names
from poolhouse.units import human_bytes

__all__ = ["Check", "Preflight", "PreflightFailed", "Report", "read_gguf_header"]


class PreflightFailed(RuntimeError):
    """A preflight check failed. Carries the report's own lines, one failure per line."""


@dataclass(frozen=True, slots=True)
class Check:
    """One question asked and answered before a load, never during one."""

    name: str
    ok: bool
    detail: str = ""


@dataclass
class Report:
    """Every check ``Preflight`` ran, and what it estimated along the way."""

    checks: list[Check] = field(default_factory=list)
    weights_bytes: int = 0
    """What a server must hold of the weights: their size on disk less a gathered lookup table
    the file carries (`poolhouse.serve.tensors.resident_bytes`)."""
    kv_estimate_bytes: int = 0

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def said(self) -> str:
        """One line per check, ``ok``/``FAIL`` first -- what ``PreflightFailed`` carries
        and what ``up --preflight-only`` prints."""
        return "\n".join(
            f"{'ok  ' if c.ok else 'FAIL'}  {c.name}" + (f": {c.detail}" if c.detail else "")
            for c in self.checks
        )


# ---------------------------------------------------------------- a GGUF's own header

def read_gguf_header(path: Path | str) -> dict[str, object]:
    """Every key/value metadata pair in a GGUF file: strings, ints, floats, bools, arrays.

    The tensor table after the pairs is not read. A header that claims more than the file
    holds raises `NotAModelFile`, a `ValueError`.
    """
    return scan_gguf(path).values


def _local_index() -> dict[str, Path]:
    """Every model file this machine already holds, by filename -- the same disk scan
    ``poolhouse.hub.on_disk()`` does, kept here with its path rather than only its size,
    because a preflight has to *open* the file to read its header."""
    from poolhouse.fleet.models import Models
    from poolhouse.hub import default_roots

    try:
        found = Models(roots=default_roots(home.home()), store=home.home()).all()
    except Exception:  # noqa: BLE001 - a machine with no models has no models
        return {}
    return {m.path.name: m.path for m in found}


def _local_shards(path: Path) -> tuple[int, Path | None, Check]:
    """Presence and completeness of a local model's shards, from its first file's name."""
    names = shard_names(path.name)
    paths = [path.parent / n for n in names]
    missing: list[str] = []
    total = 0
    for p in paths:
        try:
            size = p.stat().st_size if p.is_file() else 0
        except OSError:
            size = 0
        if size <= 0:
            missing.append(p.name)
        total += size
    ok = not missing
    detail = "complete" if ok else "missing or empty: " + ", ".join(missing)
    first = paths[0] if paths and paths[0].is_file() else None
    return total, first, Check("shards", ok, detail)


def _hf_shards(repo: str, name: str) -> tuple[int, Path | None, Check]:
    """The same check, for a repository not necessarily downloaded yet -- resolved through
    the Hub cache the way ``poolhouse models files`` reports what is already on this machine."""
    if not name:
        return 0, None, Check(
            "shards", True,
            "no file named in the reference; the server will resolve one, so there is "
            "nothing yet to check")

    from poolhouse.hub import files as hub_files

    names = shard_names(name)
    try:
        listing = dict(hub_files(repo))
    except Exception as exc:  # noqa: BLE001 - the Hub is somebody else's machine
        # What the build should hold could not even be asked, which is not the same as
        # asking and finding a shard absent -- unknown, not a measured contradiction.
        return 0, None, Check("shards", True,
                              f"could not read {repo} from the Hub ({exc}); no opinion")

    local = _local_index()
    missing: list[str] = []
    total = 0
    first_path: Path | None = None
    for shard in names:
        total += listing.get(shard, 0)
        basename = shard.rsplit("/", 1)[-1]
        found = local.get(basename)
        if found is None or not found.is_file() or found.stat().st_size <= 0:
            missing.append(shard)
        elif shard == names[0]:
            first_path = found
    ok = not missing
    detail = "complete on this machine" if ok else "not on this machine yet: " + ", ".join(missing)
    return total, first_path, Check("shards", ok, detail)


def _shards_of(spec) -> tuple[int, Path | None, Check]:
    """The weights a server holds, the first shard when it is here, and the shards check (the default ``shards_of``)."""
    if spec.is_hf_ref:
        repo, name = spec.hf_parts(spec.model)
        on_disk, first, check = _hf_shards(repo, name)
    else:
        on_disk, first, check = _local_shards(Path(spec.model))
    held = resident_bytes(on_disk, first)
    if held < on_disk:
        check = replace(check, detail=f"{check.detail}; {human_bytes(on_disk - held)} of the "
                                      f"{human_bytes(on_disk)} is a lookup table paged from disk, never held")
    return held, first, check


def _ref_bytes(ref: str | Path | None) -> int:
    """Roughly what a companion reference (a draft, an mmproj) will cost, local or on the
    Hub. Best-effort: a companion that cannot be sized costs nothing to the estimate rather
    than blocking it -- the shards check is what refuses to load, not this."""
    if not ref:
        return 0
    from poolhouse.serve.backend import ServerSpec

    parts = ServerSpec.hf_parts(ref)
    if parts is None:
        try:
            return Path(ref).stat().st_size
        except OSError:
            return 0
    repo, name = parts
    if not name:
        return 0
    try:
        from poolhouse.hub import files as hub_files

        return dict(hub_files(repo)).get(name, 0)
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------- architecture

def _architecture_check(first_file: Path | None, binary: str | Path, *,
                        read_header: Callable[[Path | str], dict[str, object]] | None = None,
                        arches: Callable[[str | Path], set[str]] | None = None) -> Check:
    """Same philosophy as ``flags_of``/``unknown_flags``: a fact that cannot be read is
    unknown, and an unknown build (or an unreadable file) is given no opinion rather than
    told it is wrong. Only a fact that *was* read, and contradicts what the build reads,
    fails -- a missing shard is still a fact; a file this cannot even open is not.

    ``read_header`` and ``arches`` are `Preflight`'s seams of the same names."""
    if first_file is None:
        return Check("architecture", True,
                     "no local copy to read yet; nothing to check until the shards check "
                     "above has something on disk")
    try:
        meta = (read_header or read_gguf_header)(first_file)
    except Exception as exc:  # noqa: BLE001
        return Check("architecture", True,
                     f"could not read {first_file} ({exc}); no opinion")

    arch = str(meta.get("general.architecture") or "")
    if not arch:
        return Check("architecture", True,
                     f"{first_file} names no general.architecture; no opinion")

    known = (arches or known_architectures)(binary)
    if not known:
        return Check("architecture", True,
                     f"{arch!r} (this build's own architectures could not be read; no opinion)")
    if _plain(arch) in {_plain(k) for k in known}:
        return Check("architecture", True, arch)
    shown = ", ".join(sorted(known)[:6]) + (" ..." if len(known) > 6 else "")
    return Check("architecture", False, f"{arch!r} -- this build reads {shown}")


def _plain(name: str) -> str:
    """An architecture name with its punctuation gone, for comparing: llama.cpp writes
    `gpt-oss`, a symbol table may say `gptoss`, and `strings` keeps whichever it finds."""
    return "".join(c for c in str(name).lower() if c.isalnum())


def known_architectures(binary: str | Path) -> set[str]:
    """The architectures a build reads: the names its own ``BUILD.json`` recorded from the source
    it was built from, else those in the managed source checkout's llama-arch.cpp and what
    `strings` finds in libllama. With neither a record nor a table, none: the `strings` guess keeps
    only some families, so alone it cannot show that a build lacks a name.

    Measured 2026-09-01: the strings guess keeps only alphanumeric words beginning with a
    family prefix, so `gpt-oss` was never in it and a preflight refused a model the same
    build had served all afternoon. The source table is the truth when it exists."""
    from poolhouse.setup import _arches

    found: set[str] = set()
    try:
        from poolhouse.serve.build_platform import arches_from_source, recorded_arches

        recorded = recorded_arches(Path(binary).resolve().parent)
        if recorded:
            return recorded
        found |= arches_from_source(Path(source_dir()))
    except Exception as exc:  # noqa: BLE001 - no source checkout, or a table that moved
        logging.getLogger(__name__).debug("Managed architecture table unavailable: %s", exc)
    return found | _arches(binary) if found else found


def source_dir() -> Path:
    """Where the managed build's source checkout lives; a seam so tests can point elsewhere."""
    from poolhouse.serve.build_paths import src_dir

    return Path(src_dir())


# Bytes per cached element for the K/V cache types llama.cpp accepts on --cache-type-k/-v.
# Block-quantised types carry a scale per 32 elements, so the average is not the nominal
# quant width -- q8_0 stores 34 bytes per 32 elements, not 32. f16 (2 bytes) is what a
# server serves with unless told otherwise, which is why it is also the default here.
_CACHE_BYTES = {
    "f32": 4.0, "f16": 2.0, "bf16": 2.0,
    "q8_0": 34 / 32, "q6_0": 28 / 32, "q5_1": 24 / 32, "q5_0": 22 / 32,
    "q4_1": 20 / 32, "q4_0": 18 / 32, "iq4_nl": 18 / 32,
}

# A load's own buffers -- the compute graph, the output buffer, the scratch space around
# the KV cache -- cost real memory beyond the weights and the KV cache itself, and none of
# it is in the GGUF's metadata. Not measured per model; a fixed floor so the fit check is
# conservative rather than reporting a load that just barely fails as one that just fits.
RUNTIME_ALLOWANCE_BYTES = 512 * 1024 * 1024


def _per_layer(value: object, n_layer: int) -> list[float]:
    """A metadata value as one number per layer.

    gemma-4-26B-A4B (measured 2026-09-01) stores `attention.head_count_kv` as an array, one
    entry per block, where a dense model stores one integer; multiplying the array by a
    float crashed the preflight and with it the load it existed to protect."""
    if isinstance(value, (list, tuple)):
        rows = [float(v) for v in value]
        if not rows:
            return []
        return (rows + [rows[-1]] * n_layer)[:n_layer]
    return [float(value)] * n_layer


def _recurrent_layers(key: Callable[[str], object], n_layer: int) -> list[bool]:
    """Which layers keep a *state* rather than a history, and so cost nothing per token.

    Three ways a GGUF says so, each read the way llama.cpp's own loader reads it: an explicit
    `attention.recurrent_layers` array wins (`models/qwen4exp.cpp`), then a 0 in a per-layer
    `attention.head_count_kv` array (`models/nemochonk.cpp`: its GDP layers), and otherwise
    `full_attention_interval = N` means every Nth layer holds a cache and the other N-1 do
    not -- `(il + 1) % N != 0` is recurrent. Qwen3.8-Flash-Next is 4, so three layers in four
    cost nothing at all as the context grows.
    """
    explicit = key("attention.recurrent_layers")
    heads = key("attention.head_count_kv")
    if not explicit and isinstance(heads, (list, tuple)) and any(not v for v in heads):
        explicit = [not v for v in heads]
    if isinstance(explicit, (list, tuple)) and explicit:
        rows = [bool(v) for v in explicit]
        return (rows + [rows[-1]] * n_layer)[:n_layer]
    interval = key("full_attention_interval")
    try:
        every = int(interval) if interval is not None else 0
    except (TypeError, ValueError):
        every = 0
    if every <= 0:
        return [False] * n_layer
    return [(il + 1) % every != 0 for il in range(n_layer)]


def trunk_layers(key: Callable[[str], object], n_layer: int) -> int:
    """How many of the ``block_count`` layers the model's own context runs: llama.cpp's
    `n_layer()`, which is ``block_count - nextn_predict_layers`` for every architecture. The
    last ones are the multi-token-prediction block, which keeps its caches in a context of
    its own (the draft head's, `_head_kv_per_token`) and holds nothing in the trunk's.

    Not handled: granite-switch, whose loader repurposes ``n_layer_nextn`` for a router layer
    that the trunk does attend (`router_layer >= 0`, `llama_model::create_memory`). It does
    not matter here because its converter writes no ``nextn_predict_layers`` key and its
    ``block_count`` counts only the real layers, so the loader adds the router layer itself
    and this subtraction never applies to a file llama.cpp wrote."""
    try:
        nextn = int(key("nextn_predict_layers") or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return n_layer
    return n_layer - nextn if 0 < nextn < n_layer else n_layer


def recurrent_state_bytes(found: Mapping[str, object]) -> int:
    """Bytes one sequence keeps in its recurrent layers (state-space and delta-rule layers)."""
    arch = str(found.get("general.architecture") or "")
    n_layer = int(found.get(f"{arch}.block_count") or 0)
    if not n_layer:
        return 0

    def key(suffix: str) -> object:
        return found.get(f"{arch}.{suffix}")

    steps = sum(_recurrent_layers(key, n_layer)[:trunk_layers(key, n_layer)])
    if not steps:
        return 0
    conv, inner = int(key("ssm.conv_kernel") or 0), int(key("ssm.inner_size") or 0)  # type: ignore[call-overload]
    state, groups = int(key("ssm.state_size") or 0), int(key("ssm.group_count") or 0)  # type: ignore[call-overload]
    if not (conv and inner and state):
        return 0
    if arch == "nemochonk":
        # `llama_hparams::n_embd_r/_s` where `ssm_householder_count` is set (3, fixed by the model source).
        width = groups * state
        per_layer = (max(conv - 1, 0) * (width + 3 * (width + inner)) + state * state * groups) * 4
    else:
        per_layer = (max(conv - 1, 0) * (inner + 2 * max(groups, 1) * state) + state * inner) * 4
    return steps * per_layer


_POOLED_ROW = {"qwen4exp": 2}
"""Values a sparse-attention indexer caches per cell beside its key when it pools blocks of
cells (`attention.compress_ratios`): llama.cpp's `indexer_kpool_row`, which `qwen4exp` sets to 2
(raw key | pooled key) and every other architecture leaves at its default of 3."""
_POOLED_ROW_DEFAULT = 3


def _indexer_values(key: Callable[[str], object], arch: str) -> int:
    """Values the sparse-attention indexer keeps per token on each layer that holds a cache.

    `llama_memory_hybrid_idx` gives it a cache of its own with a single key head of
    ``indexer.key_length`` and no V (it is declared MLA-shaped so none is allocated); a model
    that pools its keys stores the pooled row beside the raw one. 0 when the header names no
    indexer."""
    try:
        width = int(key("attention.indexer.key_length") or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0
    ratios = key("attention.compress_ratios")
    pooled = isinstance(ratios, (list, tuple)) and any(ratios)
    return width * (_POOLED_ROW.get(arch, _POOLED_ROW_DEFAULT) if pooled else 1)


def _sliding_layers(key: Callable[[str], object], n_layer: int) -> list[bool]:
    """Which layers see only a window, read the way `llama_hparams::set_swa_pattern` writes it.

    `attention.sliding_window_pattern` is a bool per layer in gemma4 and a *period* in
    gemma3 and cohere2, and llama.cpp reads either through the same `get_key_or_arr`. A
    model that names a window and no pattern gets llama.cpp's own default period of 2 --
    which is gpt-oss, where the even layers slide and the odd ones do not.
    """
    pattern = key("attention.sliding_window_pattern")
    if isinstance(pattern, (list, tuple)) and pattern:
        rows = [bool(v) for v in pattern]
        return (rows + [rows[-1]] * n_layer)[:n_layer]
    period = 0
    if isinstance(pattern, bool):
        period = 0
    elif isinstance(pattern, (int, float)):
        period = int(pattern)
    elif key("attention.sliding_window"):
        period = 2
    if period <= 0:
        return [False] * n_layer
    return [il % period < (period - 1) for il in range(n_layer)]


def kv_holding_layers(key: Callable[[str], object], n_layer: int) -> list[bool]:
    """Which layers keep a K/V cache in the model's own context: not a recurrent layer, not
    one that reads the cache of an earlier layer (``shared_kv_layers``), and not the
    prediction block after the trunk (`trunk_layers`)."""
    recurrent = _recurrent_layers(key, n_layer)
    try:
        shared = int(key("attention.shared_kv_layers") or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        shared = 0
    holds = min(n_layer - shared if shared > 0 else n_layer, trunk_layers(key, n_layer))
    return [not recurrent[il] and il < holds for il in range(n_layer)]


def _kv_estimate_bytes(meta: dict[str, object], context: int,
                       cache_type_k: str, cache_type_v: str, batch: int = 0) -> int:
    """``sum over the layers that hold one of n_kv_heads * head_dim * span * bytes`` -- 0
    when the GGUF does not carry the keys this needs, which is a real answer, not a failure
    to read. Never raises: an estimate that cannot be made is unknown, and a preflight that
    crashes a load has defeated itself.

    Not every layer holds a cache and not every cache spans the context, which is the whole
    difference between this and the flat multiplication it used to be:

    * a **recurrent** layer keeps a fixed state per sequence, so it costs nothing per token
      -- three layers in four of Qwen3.8-Flash-Next (`full_attention_interval = 4`);
    * a **sliding-window** layer holds its window and no more, in its own `key_length_swa`
      -- gemma4 (a bool per layer, a 512-token window) and gpt-oss (128, every other layer);
    * a **shared-KV** layer holds nothing of its own -- gemma4's `shared_kv_layers = 18`
      says the last eighteen read the cache the layers before them wrote.

    * a **sparse-attention** layer (`attention.indexer.key_length` in the header:
      Qwen3.8-Flash-Next, Qwen4) keeps a second cache beside its K/V for the indexer: one
      key head, no V, and a pooled row beside the raw one (`_indexer_values`). It is a
      fraction of the layer's own K/V, not a copy of it: `llama_memory_hybrid_idx` shapes it
      as an MLA cache. (The build measured on 2026-09-02, `92cedc867`, made it a copy:
      48K a token on Flash-Next where the twelve layers' K/V alone were 24K; builds since
      allocate the smaller one. `poolhouse serve fit --measure` is the check.)
    * the **prediction block** (`nextn_predict_layers`, the last layers of `block_count`) is
      not part of the trunk: it keeps its caches in a context of its own, which is the
      draft head's to count (`_head_kv_per_token`).

    It is still an estimate, and still only the fallback: the compute buffers are not in the
    header at all, and a recurrent layer's per-sequence state is not either.
    `poolhouse serve fit` is the measured answer; this is what there is before anybody has
    measured one.
    """
    try:
        arch = str(meta.get("general.architecture") or "")
        if not arch:
            return 0

        def key(suffix: str) -> object:
            return meta.get(f"{arch}.{suffix}")

        n_layer = int(key("block_count") or 0)
        if not (n_layer and context):
            return 0
        kv_heads = _per_layer(key("attention.head_count_kv") or 0, n_layer)

        fallback = key("attention.key_length")
        if not fallback:
            embed, n_head = key("embedding_length"), key("attention.head_count")
            if embed and n_head:
                heads = _per_layer(n_head, n_layer)
                fallback = [float(embed) / h if h else 0.0 for h in heads]
        key_dim = _per_layer(fallback or 0, n_layer)
        value_dim = _per_layer(key("attention.value_length") or fallback or 0, n_layer)
        key_swa = _per_layer(key("attention.key_length_swa") or fallback or 0, n_layer)
        # A model that names a narrower key for its windowed layers has a narrower value
        # there too (gemma4 refuses to load if they differ), so the SWA key is a better
        # fallback for the SWA value than the full-attention one is.
        value_swa = _per_layer(
            key("attention.value_length_swa") or key("attention.key_length_swa")
            or key("attention.value_length") or fallback or 0, n_layer)
        if not any(kv_heads) or not any(key_dim):
            return 0

        holding = kv_holding_layers(key, n_layer)
        sliding = _sliding_layers(key, n_layer)
        window = int(key("attention.sliding_window") or 0)

        bytes_k = _CACHE_BYTES.get(cache_type_k.lower(), 2.0) if cache_type_k else 2.0
        bytes_v = _CACHE_BYTES.get(cache_type_v.lower(), 2.0) if cache_type_v else 2.0
        indexer = _indexer_values(key, arch) * bytes_k

        total = 0.0
        for il in range(n_layer):
            if not holding[il]:
                continue
            swa = sliding[il] and window > 0
            held = -(-(window + batch) // 256) * 256 if batch else window
            span = min(context, held) if swa else context
            k_dim = key_swa[il] if swa else key_dim[il]
            v_dim = value_swa[il] if swa else value_dim[il]
            total += (kv_heads[il] * (k_dim * bytes_k + v_dim * bytes_v) + indexer) * span
        return int(total)
    except Exception:  # noqa: BLE001 - an estimate that cannot be made is 0, never a crash
        return 0


def _head_kv_per_token(meta: dict[str, object], type_k: str, type_v: str) -> int:
    """Bytes of KV cache a next-token-prediction head keeps per token, from its header.

    0 for anything that is not one: a head shares its target's tensors and carries the
    target's ``block_count``, so only ``nextn_predict_layers`` says how many layers of its
    own llama.cpp builds -- and only those hold a cache: their K/V and, when the header names a
    sparse-attention indexer, its cache too (`_indexer_values`).
    """
    try:
        arch = str(meta.get("general.architecture") or "")
        layers = int(meta.get(f"{arch}.nextn_predict_layers") or 0)
        if not (arch and layers > 0):
            return 0
        heads = _per_layer(meta.get(f"{arch}.attention.head_count_kv") or 0, 1)[0]
        key_dim = float(meta.get(f"{arch}.attention.key_length") or 0)  # type: ignore[arg-type]
        value_dim = float(meta.get(f"{arch}.attention.value_length")  # type: ignore[arg-type]
                          or key_dim)
        bytes_k = _CACHE_BYTES.get((type_k or "f16").lower(), 2.0)
        bytes_v = _CACHE_BYTES.get((type_v or type_k or "f16").lower(), 2.0)
        indexer = _indexer_values(lambda suffix: meta.get(f"{arch}.{suffix}"), arch) * bytes_k
        return int(layers * (heads * (key_dim * bytes_k + value_dim * bytes_v) + indexer))
    except (TypeError, ValueError, IndexError):
        return 0


def _embeds_head(spec) -> bool:
    """Whether ``spec`` is served with the weights' own prediction block: no draft file, the
    multi-token-prediction ``--spec-type`` (which `serve.mtp.applied` sets for the head it
    picks), not switched off with ``mtp=False``, and weights that carry ``blk.N.nextn.*``
    tensors (`serve.tensors.embeds_head`)."""
    if getattr(spec, "draft", None) or getattr(spec, "mtp", None) is False:
        return False
    return (getattr(spec, "spec_type", "") == MTP_SPEC_TYPE
            and embeds_head(Path(str(spec.model))))


def draft_kv_estimate_bytes(
        spec, *, read_header: Callable[..., dict[str, object]] | None = None) -> int:
    """Bytes of KV cache the draft head this spec uses keeps, at the spec's context.

    The head is the file ``spec.draft`` names or, with none named and multi-token prediction
    on, the block embedded in the weights themselves (`_embeds_head`): the block keeps its
    caches in a context of its own either way. 0 when there is no head, or its file is not on
    this machine to read. llama.cpp stores the head's cache at f16 unless told otherwise;
    poolhouse tells it q8_0 unless ``spec_draft_type_k/v`` say otherwise
    (`poolhouse.serve.kvcache`), whatever the target's own cache type is.
    """
    ref = str(getattr(spec, "draft", "") or "")
    if not ref and not _embeds_head(spec):
        return 0
    if not ref:
        path = Path(str(spec.model))
    else:
        path = home.expand(ref)
        if read_header is None and not path.is_file():
            found = _local_index().get(ref.replace("\\", "/").rsplit("/", 1)[-1])
            if found is None:
                return 0
            path = found
    try:
        meta = (read_header or read_gguf_header)(path)
    except (OSError, ValueError, KeyError, struct.error):
        return 0
    try:
        target = (read_header or read_gguf_header)(Path(str(spec.model)))
    except (OSError, ValueError, KeyError, struct.error):
        target = {}
    kept = kvcache.effective(spec, target)
    type_k, type_v = kept.draft_k or "f16", kept.draft_v or kept.draft_k or "f16"
    context = int(getattr(spec, "context", 0) or 0)
    per_token = _head_kv_per_token(meta, type_k, type_v)
    if per_token or not ref:
        return per_token * max(0, context)
    return (_kv_estimate_bytes(meta, context, type_k, type_v)
            + recurrent_state_bytes(meta) * max(1, int(getattr(spec, "parallel", 1))))


def _fit_check(weights_bytes: int, draft_bytes: int, mmproj_bytes: int, kv_bytes: int,
              limit_bytes: int) -> Check:
    total = weights_bytes + draft_bytes + mmproj_bytes + kv_bytes + RUNTIME_ALLOWANCE_BYTES
    pieces = (f"weights {human_bytes(weights_bytes)}"
              + (f", draft {human_bytes(draft_bytes)}" if draft_bytes else "")
              + (f", mmproj {human_bytes(mmproj_bytes)}" if mmproj_bytes else "")
              + f", kv+runtime est {human_bytes(kv_bytes + RUNTIME_ALLOWANCE_BYTES)}")
    if not limit_bytes:
        return Check("fit", True, f"{human_bytes(total)} estimated ({pieces}); "
                                  "no machine memory limit is known to compare against")
    ok = total <= limit_bytes
    verb = "fits under" if ok else "exceeds"
    return Check("fit", ok,
                f"{human_bytes(total)} estimated {verb} the {human_bytes(limit_bytes)} this machine "
                f"may use ({pieces})")


def _measured_fit_check(spec, limit_bytes: int,
                        fits: Callable[[], list] | None = None) -> Check | None:
    """Whether a real measurement of this model says the settings asked for fit, in place of
    the analytic estimate above.

    A record prices the load from what landed on the GPU, not the file: a gathered lookup
    table is paged a row at a time and its file size is never resident. None when no
    record exists and the spec is an ordinary ask; a context YaRN was turned on to reach
    says so even without one, since that is where the estimate is known to undercount.
    """
    from poolhouse.fleet.plan import fit_for
    from poolhouse.serve.fit import records

    every = (fits or records)()
    found = fit_for(str(spec.model), every,
                    cache_type=kvcache.effective(spec).said, spec=spec.spec_type)
    if found is None:
        if spec.rope_scaling != "yarn":
            return None
        return Check("fit (measured)", True,
                     "no measured record for this model; the estimate above is what stands")
    at = found.at_room(limit_bytes)
    slots = max(1, int(spec.parallel or 1))
    per_slot_context = int(spec.context) // slots
    loaded, per_slot = at.line(per_slot_context)
    total = loaded + per_slot * slots
    pieces = (f"measured on {found.model} ({found.cache_type}"
              + (f", {found.spec}" if found.spec else "") + "): "
              f"loaded {human_bytes(loaded)}, +{human_bytes(per_slot)} a slot at "
              f"{per_slot_context:,} tokens ({at.per_token:,} B/token)"
              + (f" x {slots}" if slots > 1 else ""))
    if not limit_bytes:
        return Check("fit (measured)", True,
                     f"{human_bytes(total)} {pieces}; no machine memory limit is known to "
                     "compare against")
    ok = total <= limit_bytes
    verb = "fits under" if ok else "exceeds"
    return Check("fit (measured)", ok,
                f"{human_bytes(total)} {verb} the {human_bytes(limit_bytes)} this machine may use "
                f"({pieces})")


# ---------------------------------------------------------------- flags (reuses backend.py)

# The cache-type flags and the spec field each one carries: the main model, then the draft.
CACHE_TYPE_FLAGS = (("--cache-type-k", "cache_type_k"), ("--cache-type-v", "cache_type_v"),
                    ("--spec-draft-type-k", "spec_draft_type_k"),
                    ("--spec-draft-type-v", "spec_draft_type_v"))


def wrong_cache_types(spec, binary: str | Path, *,
                      values: Callable[..., frozenset[str]]) -> list[str]:
    """One line per cache type this spec asks for that the build's ``--help`` does not list.

    ``values`` is `poolhouse.serve.backend.values_of`. A flag whose help names no list is
    skipped, the way an unreadable ``--help`` is.
    """
    reader = values
    kept = kvcache.effective(spec)
    effective = {"cache_type_k": kept.k, "cache_type_v": kept.v,
                 "spec_draft_type_k": kept.draft_k, "spec_draft_type_v": kept.draft_v}
    wrong = []
    for flag, field_name in CACHE_TYPE_FLAGS:
        asked = str(effective.get(field_name, ""))
        allowed = reader(binary, flag) if asked else frozenset()
        if allowed and asked not in allowed:
            wrong.append(f"{flag} {asked} is not one of {', '.join(sorted(allowed))}")
    return wrong


def _flags_check(spec, binary: str | Path, *,
                 flags: Callable[[str | Path], frozenset[str]] | None = None) -> Check:
    """Every flag ``command(spec)`` emits, and every cache type it names, is one the
    build's ``--help`` lists. ``flags`` stands in for `flags_of` when handed in
    (`Preflight`'s seam); the argv is always built for real, because building it is where a
    spec the backend refuses is found out."""
    from poolhouse.serve.backend import (
        LlamaServerBackend,
        flags_of,
        unknown_flags,
        values_of,
    )

    known = (flags or flags_of)(binary)
    if not known:
        return Check("flags", True, "could not read this build's --help; no opinion")
    # An `hf:` reference is fetched and served by path at start(); this check is about flags,
    # not files, so it builds the argv with a stand-in path for each.
    held = {name: Path(f"{name}.gguf") for name in ("model", "draft", "mmproj")
            if getattr(spec, name) and spec.hf_parts(getattr(spec, name)) is not None}
    argv = LlamaServerBackend(binary=binary).command(replace(spec, **held))
    lacking = unknown_flags(argv, known)
    wrong = wrong_cache_types(spec, binary, values=values_of)
    if lacking or wrong:
        detail = "; ".join([*(f"no {flag}" + (f", it has {near}" if near else "")
                              for flag, near in lacking), *wrong])
        return Check("flags", False, detail)
    return Check("flags", True, "every flag and cache type this spec would emit is one "
                                "this build accepts")


# ---------------------------------------------------------------- the whole thing

def Preflight(spec, *, binary: str | Path, limit_bytes: int = 0,
              shards_of: Callable[[Any], tuple[int, Path | None, Check]] | None = None,
              read_header: Callable[[Path | str], dict[str, object]] | None = None,
              arches: Callable[[str | Path], set[str]] | None = None,
              flags: Callable[[str | Path], frozenset[str]] | None = None,
              ref_bytes: Callable[[str | Path | None], int] | None = None,
              fits: Callable[[], list] | None = None) -> Report:
    """Everything worth knowing about ``spec`` before a process is started for it.

    Every check runs and is recorded even after one fails -- a report that stopped at the
    first failure would hide a second, unrelated one behind it, and the whole point of
    asking before the load is asking everything at once rather than one slow round at a time.

    The six keyword seams are where the facts come from, and each defaults to the real
    reader: ``shards_of(spec)`` is `_shards_of` (the disk, or the Hub cache),
    ``read_header(path)`` is `read_gguf_header`, ``arches(binary)`` is
    `known_architectures`, ``flags(binary)`` is `flags_of`, ``ref_bytes(ref)`` is
    `_ref_bytes` (a companion's size, local or on the Hub), ``fits()`` is
    `poolhouse.serve.fit.records` (every model this machine or the package has measured).
    They exist so a test can hand in facts that touch no file and no binary, and every
    check's own code -- the shard arithmetic, the KV estimate, the fit, and the argv
    `_flags_check` builds -- still runs over the spec. A caller serving a model passes none.
    """
    report = Report()

    weights_bytes, first_file, shards = (shards_of or _shards_of)(spec)
    report.checks.append(shards)
    report.weights_bytes = weights_bytes

    report.checks.append(_architecture_check(first_file, binary, read_header=read_header,
                                             arches=arches))

    meta: dict[str, object] = {}
    if first_file is not None:
        try:
            meta = (read_header or read_gguf_header)(first_file)
        except Exception:  # noqa: BLE001 - already reported by the architecture check
            meta = {}

    kept = kvcache.effective(spec, meta)
    kv_bytes = _kv_estimate_bytes(meta, spec.context, kept.k or "f16", kept.v or "f16")
    report.kv_estimate_bytes = kv_bytes
    state_and_draft = (recurrent_state_bytes(meta) * max(1, spec.parallel)
                       + draft_kv_estimate_bytes(spec, read_header=read_header))
    sized = ref_bytes or _ref_bytes
    draft_bytes = sized(spec.draft)
    mmproj_bytes = sized(spec.mmproj)
    estimate = _fit_check(weights_bytes, draft_bytes, mmproj_bytes, kv_bytes + state_and_draft, limit_bytes)
    measured = _measured_fit_check(spec, limit_bytes, fits=fits)
    if measured is not None and "no measured record" not in measured.detail:
        # the record decides; the estimate is kept for the reader, never the verdict
        estimate = Check("fit (estimate)", True, estimate.detail)
    report.checks.append(estimate)
    if measured is not None:
        report.checks.append(measured)

    report.checks.append(_flags_check(spec, binary, flags=flags))
    return report
