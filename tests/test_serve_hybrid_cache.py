"""What a hybrid model's caches cost: only the layers that keep a history grow with the context.

Qwen4-35B-A3B (arch `qwen4exp`) is 40 layers and one multi-token-prediction block: three in
four layers are linear attention (a fixed state per sequence), ten keep a K/V cache, and a
sparse-attention indexer keeps one more cache beside each of those ten. The header values below
are the ones in unsloth's `Qwen4-35B-A3B-UD-Q6_K_XL` file (read 2026-12-06); the expected bytes
are worked out here from llama.cpp's own allocation (`llama_model::create_memory`, the
`qwen4exp` branch, and `llama_memory_hybrid_idx`):

* the trunk's K/V: `n_layer() = block_count - nextn_predict_layers` = 40 layers, of which the
  non-recurrent ones (`recurrent_layers` is False) hold 2 KV heads x (256 K + 256 V) values;
* the indexer: one key head of `indexer.key_length` 128, cached as a raw and a pooled row
  (256 values) and no V, on the same ten layers;
* the MTP block's own context, when a draft head is used: one layer of each of the above;
* the recurrent state of each linear layer: (conv_kernel - 1) x (inner + 2 x groups x state)
  plus state x inner, in f32.

Every header here is written to a real GGUF file and read back by the estimator.
"""

from __future__ import annotations

import pytest
from plan_fixtures import Q8_0, sized, write_shard

from poolhouse.serve import estimate as est, wired
from poolhouse.serve.admission import estimate_bytes
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.mtp import KIND
from poolhouse.serve.preflight import _kv_estimate_bytes, recurrent_state_bytes
from tests.kit.gguf import write_gguf

GIB = 1024**3
TOKENS = 1_048_576
Q8 = 34 / 32


def qwen4(**extra) -> dict:
    """The attention, state and indexer keys of the real Qwen4-35B-A3B trunk file."""
    return {
        "general.architecture": "qwen4exp", "qwen4exp.block_count": 41,
        "qwen4exp.context_length": TOKENS, "qwen4exp.embedding_length": 2048,
        "qwen4exp.attention.head_count": 16, "qwen4exp.attention.head_count_kv": 2,
        "qwen4exp.attention.key_length": 256, "qwen4exp.attention.value_length": 256,
        "qwen4exp.expert_count": 256, "qwen4exp.expert_used_count": 8,
        "qwen4exp.nextn_predict_layers": 1,
        "qwen4exp.ssm.conv_kernel": 4, "qwen4exp.ssm.state_size": 128,
        "qwen4exp.ssm.group_count": 16, "qwen4exp.ssm.time_step_rank": 32,
        "qwen4exp.ssm.inner_size": 4096,
        "qwen4exp.attention.recurrent_layers": [True, True, True, False] * 10 + [False],
        "qwen4exp.full_attention_interval": 4,
        "qwen4exp.attention.indexer.head_count": 4,
        "qwen4exp.attention.indexer.key_length": 128, "qwen4exp.attention.indexer.top_k": 2048,
        "qwen4exp.attention.compress_ratios": [0, 0, 0, 4] * 10 + [4], **extra}


def served(tmp_path, meta, **setup):
    path = write_gguf(tmp_path / "model.gguf", meta)
    return est.estimate(path, est.Setup(flash_attn=True, **setup))


@pytest.mark.parametrize("kind, width", [("f16", 2.0), ("q8_0", Q8)])
def test_a_million_tokens_cost_ten_layers_of_kv_and_their_indexer(tmp_path, kind, width):
    got = served(tmp_path, qwen4(), context=TOKENS, kv_cache_type=kind)
    kv = 10 * 2 * (256 + 256) * width * TOKENS
    indexer = 10 * 128 * 2 * width * TOKENS
    assert got.kv_cache_bytes == pytest.approx(kv + indexer, rel=0.01)
    if kind == "f16":
        assert got.kv_cache_bytes / GIB == pytest.approx(25.0, rel=0.01)


def test_the_prediction_block_holds_nothing_in_the_trunks_cache(tmp_path):
    with_head = served(tmp_path, qwen4(), context=4096)
    without = served(tmp_path, qwen4(**{"qwen4exp.nextn_predict_layers": 0,
                                        "qwen4exp.block_count": 40}), context=4096)
    assert with_head.kv_cache_bytes == without.kv_cache_bytes
    assert with_head.kv_cache_bytes == pytest.approx(
        (10 * 2 * 512 + 10 * 256) * 34 / 32 * 4096, rel=0.001)


def test_the_recurrent_layers_cost_a_fixed_state_per_slot_not_per_token(tmp_path):
    per_layer = (3 * (4096 + 2 * 16 * 128) + 128 * 4096) * 4
    assert recurrent_state_bytes(qwen4()) == 30 * per_layer
    one = served(tmp_path, qwen4(), context=4096, parallel=1)
    two = served(tmp_path, qwen4(), context=4096, parallel=2)
    assert one.state_bytes == 30 * per_layer
    assert two.state_bytes == 2 * 30 * per_layer
    long = served(tmp_path, qwen4(), context=TOKENS, parallel=1)
    assert long.state_bytes == one.state_bytes


def test_the_draft_head_keeps_its_own_block_and_indexer_at_the_draft_cache_type(tmp_path):
    head = write_gguf(tmp_path / "mtp.gguf", qwen4())
    target = write_gguf(tmp_path / "model.gguf", qwen4())
    at = est.Setup(context=100_000, draft=head, draft_cache_type="f16", flash_attn=True)
    got = est.estimate(target, at)
    assert got.breakdown["Draft KV cache"] == (2 * 512 + 256) * 2 * 100_000
    q8 = est.estimate(target, est.Setup(context=100_000, draft=head, flash_attn=True))
    assert q8.breakdown["Draft KV cache"] == int((2 * 512 + 256) * Q8 * 100_000)


def plain(layers=32, kv_heads=8, dim=128, **extra) -> dict:
    return {"general.architecture": "llama", "llama.block_count": layers,
            "llama.attention.head_count": 32, "llama.attention.head_count_kv": kv_heads,
            "llama.attention.key_length": dim, "llama.attention.value_length": dim, **extra}


@pytest.mark.parametrize("meta, context, kind, expected", [
    (plain(), 4096, "f16", 536_870_912),
    (plain(), 4096, "q8_0", 285_212_672),
    (plain(layers=28, kv_heads=4, dim=64), 32768, "f16", 939_524_096),
])
def test_a_plain_transformer_costs_exactly_what_it_did(meta, context, kind, expected):
    """Pinned from the estimator before hybrid layouts were counted: layers x KV heads x
    (K + V) x context x the cache type's width, none of it recurrent."""
    assert _kv_estimate_bytes(meta, context, kind, kind) == expected
    assert recurrent_state_bytes(meta) == 0


def test_a_plain_header_with_a_prediction_block_does_not_count_it_in_the_trunk():
    """llama.cpp's `n_layer()` is `block_count - nextn_predict_layers` for every architecture."""
    meta = plain(layers=33, **{"llama.nextn_predict_layers": 1})
    assert _kv_estimate_bytes(meta, 4096, "f16", "f16") == 536_870_912


def test_another_hybrid_layout_is_read_from_its_own_header_without_an_indexer(tmp_path):
    """Qwen3.8-Flash-Next-style: one layer in four keeps K/V, the rest are recurrent."""
    meta = {"general.architecture": "qwen35", "qwen35.block_count": 16,
            "qwen35.attention.head_count_kv": 2, "qwen35.attention.key_length": 256,
            "qwen35.attention.value_length": 256, "qwen35.full_attention_interval": 4}
    assert _kv_estimate_bytes(meta, 1000, "f16", "f16") == 4 * 2 * 512 * 2 * 1000


def test_nemochonk_layers_with_no_kv_head_are_recurrent():
    """NemoChonk-Nano-95B's header: 8 of 40 layers hold a KV head, the other 32 keep a fixed state.
    The figures are what llama.cpp 517de4be6 allocated for it, without a draft head."""
    heads = [1 if il in (3, 7, 12, 17, 22, 27, 32, 36) else 0 for il in range(40)]
    meta = {"general.architecture": "nemochonk", "nemochonk.block_count": 40,
            "nemochonk.attention.head_count_kv": heads, "nemochonk.attention.key_length": 256,
            "nemochonk.attention.value_length": 256, "nemochonk.attention.indexer.key_length": 128,
            "nemochonk.ssm.conv_kernel": 4, "nemochonk.ssm.inner_size": 1536,
            "nemochonk.ssm.state_size": 128, "nemochonk.ssm.group_count": 24}
    assert _kv_estimate_bytes(meta, 32768, "q8_0", "q8_0") == (136 + 34) * 2**20
    assert round(recurrent_state_bytes(meta) / 2**20, 2) == 54.19


def embedding(tmp_path, name="model.gguf"):
    """A Qwen4 trunk file that carries its prediction block: the header names it
    (`nextn_predict_layers`) and the tensor table has the `blk.40.nextn.*` tensors that
    `serve.mtp.embeds_head` looks for."""
    return write_shard(tmp_path / name, qwen4(), [
        sized("blk.3.attn_q.weight", Q8_0, (2048, 4096)),
        sized("blk.40.nextn.eh_proj.weight", Q8_0, (4096, 2048)),
        sized("blk.40.nextn.enorm.weight", Q8_0, (2048,))])


def test_the_wiring_limit_counts_the_embedded_prediction_block(tmp_path, monkeypatch):
    """`poolhouse serve wire`: the head's cache is its block's K/V and indexer at the context
    asked, not the trunk's total shared out by layers."""
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    hooks = wired.Hooks(total=64 * GIB, current=0, others=0)
    got = wired.plan(str(embedding(tmp_path)), wired.Ask(context=100_000, kv="f16", mtp=True),
                     hooks)
    counted = dict(got.counted)
    assert counted["KV cache"] == (10 * 1024 + 10 * 256) * 2 * 100_000
    assert counted["MTP head KV cache"] == (1024 + 256) * 2 * 100_000


@pytest.mark.parametrize("kind, width", [("f16", 2.0), ("q8_0", Q8)])
def test_a_fit_check_counts_the_embedded_head_when_multi_token_prediction_is_on(
        tmp_path, kind, width):
    """The real Qwen4 file embeds its head, so the spec names no draft file. The block keeps
    one layer of K/V and indexer in its own context at the draft cache type, which the
    admission estimate and the preflight must hold room for."""
    path = embedding(tmp_path)
    plain = ServerSpec(model=path, context=1_048_576)
    drafted = ServerSpec(model=path, context=1_048_576, spec_type=KIND, mtp=True,
                         spec_draft_type_k=kind, spec_draft_type_v=kind)
    head = int((2 * 512 + 256) * width * 1_048_576)
    assert estimate_bytes(drafted) - estimate_bytes(plain) == head
    off = ServerSpec(model=path, context=1_048_576, spec_type=KIND, mtp=False)
    assert estimate_bytes(off) == estimate_bytes(plain)
    assert head / GIB == pytest.approx(2.5 if kind == "f16" else 1.33, rel=0.01)


def test_the_layout_lists_the_prediction_block_apart_from_the_attention_layers(tmp_path):
    from poolhouse.serve.layout import layout, render

    got = layout(embedding(tmp_path))
    assert got.layers("full") == [3, 7, 11, 15, 19, 23, 27, 31, 35, 39]
    assert got.layers("prediction") == [40] and len(got.layers("recurrent")) == 30
    assert "- prediction block: 1 -- 40" in render(got)
