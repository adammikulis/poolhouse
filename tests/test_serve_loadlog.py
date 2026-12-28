"""What `parse_load_log` reads off a llama.cpp load log: the caches, the compute buffers, and where the weights went.

Every log is invented (``tests/kit/loadlogs.py``). No model is served.
"""

from __future__ import annotations

from poolhouse.serve.fit import Fit, render
from poolhouse.serve.loadlog import Measured, parse_load_log
from tests.kit.fit import GIB, MIB
from tests.kit.loadlogs import (
    DENSE_LOG,
    DRAFTED_LOG,
    HYBRID_LOG,
    ISWA_LOG,
    SPARSE_DRAFTED_LOG,
    SPARSE_LOG,
    THREE_LOG,
    WEIGHTS_LOG,
)


class TestParsingALoadLog:
    def test_a_dense_model_is_its_base_cache_divided_by_its_cells(self):
        """1024 MiB over 32768 cells is 32 KiB a token, and nothing fixed per sequence.

        Mutation: divide by the layers, or by the sequences.
        """
        got = parse_load_log(DENSE_LOG)
        assert got.measured
        assert got.per_token == 1024 * MIB // 32768 == 32768
        assert got.per_seq == 0
        assert got.compute == (304 + 72) * MIB
        assert got.cache_type == "f16"
        assert got.kv_layers == 32
        assert got.recurrent_layers == 0
        assert got.cells == 32768
        assert got.model_file == "thornfield-8B-Q4_K_M.gguf"
        assert got.build == "a1b2c3d"

    def test_a_cache_with_no_shared_stream_is_divided_by_every_stream_it_cost(self):
        """`n_seq_max/n_stream` -- one stream is one shared buffer sized for every
        sequence; more than one is a separate full-size copy per sequence, and the size
        llama.cpp prints is already summed over every stream it made. Two streams of
        1024 MiB each print as 2048 MiB total; the per-token cost is still 1024 MiB over
        32768 cells, not double that.

        Mutation: divide by cells alone and this reads 64 KiB, twice the real cost.
        """
        two_streams = DENSE_LOG.replace(
            "size =  1024.00 MiB ( 32768 cells,  32 layers,  2/1 seqs)",
            "size =  2048.00 MiB ( 32768 cells,  32 layers,  2/2 seqs)")
        got = parse_load_log(two_streams)
        assert got.per_token == 1024 * MIB // 32768 == 32768

    def test_a_recurrent_state_is_charged_per_sequence_and_not_per_token(self):
        """The recurrent cache does not grow with the context -- 24 MiB for two sequences
        is 12 MiB each however long they get, which is the whole reason the architecture
        is worth serving at a long context.

        Mutation: add the recurrent bytes into per_token, or forget to divide by the seqs.
        """
        got = parse_load_log(HYBRID_LOG)
        assert got.per_token == 384 * MIB // 32768 == 12288
        assert got.per_seq == 24 * MIB // 2 == 12 * MIB
        assert got.recurrent_layers == 36
        assert got.kv_layers == 12
        assert got.compute == 512 * MIB

    def test_a_sliding_window_cache_is_the_second_line_and_costs_per_sequence(self):
        """Two `llama_kv_cache: size` lines: the base at the context, the SWA one at 1536
        cells. Only the first is per-token; the second is a fixed cost per sequence.

        Mutation: sum both into per_token, which is what counting every layer as full
        attention does and what this whole module exists because of.
        """
        got = parse_load_log(ISWA_LOG)
        assert got.per_token == 256 * MIB // 32768 == 8192
        assert got.per_seq == 48 * MIB // 2 == 24 * MIB
        assert got.swa_cells == 1536
        assert got.kv_layers == 8 + 24
        assert got.cells == 32768

    def test_a_draft_head_loaded_after_the_target_is_not_read_as_the_target(self):
        """Both models print the same lines; the target loads first. Mutation: parse the
        whole log at once, and an 8B model reports a 3 MiB cache."""
        assert parse_load_log(DRAFTED_LOG).per_token == parse_load_log(DENSE_LOG).per_token
        assert parse_load_log(DRAFTED_LOG).compute == (304 + 72) * MIB

    def test_a_log_at_the_servers_own_verbosity_says_nothing_rather_than_raising(self):
        """Every line this reads is an LLAMA_LOG_INFO, which maps to LOG_LEVEL_TRACE, so
        verbosity 3 -- the server's default -- prints none of them. That is an empty
        measurement, not a crash and not a zero pretending to be a number."""
        quiet = ("0.12.434.595 I cmn  common_param: verbosity = 3\n"
                 "0.12.434.597 W srv  llama_server: CORS is set to allow all origins\n")
        got = parse_load_log(quiet)
        assert got == Measured()
        assert not got.measured

    def test_the_kv_buffer_line_is_not_mistaken_for_the_size_line(self):
        """`llama_kv_cache: Metal KV buffer size = 1024.00 MiB` is the allocation, not the
        summary, and it carries no cells to divide by. Mutation: match on 'buffer size'."""
        only_buffers = ("llama_kv_cache:      Metal KV buffer size =  1024.00 MiB\n"
                        "llama_memory_recurrent:  Metal RS buffer size =    24.00 MiB\n")
        assert parse_load_log(only_buffers) == Measured()

    def test_a_reserve_that_ran_twice_is_counted_once_per_backend(self):
        """`sched_reserve` prints one line per backend and can run again after the memory
        changes. Mutation: sum every line, and the compute buffers double."""
        twice = DENSE_LOG + (
            "0.00.500.000 I sched_reserve:      Metal compute buffer size =   304.00 MiB\n"
            "0.00.500.001 I sched_reserve:        CPU compute buffer size =    72.00 MiB\n")
        assert parse_load_log(twice).compute == (304 + 72) * MIB

    def test_a_quantised_cache_is_named_and_a_mixed_one_says_both(self):
        mixed = DENSE_LOG.replace("K (f16)", "K (q8_0)").replace("V (f16)", "V (q4_0)")
        assert parse_load_log(mixed).cache_type == "q8_0/q4_0"


class TestWhereTheWeightsWent:
    """The `load_tensors` lines: which backend took what, and what stayed mapped.

    This is the whole reason a 103.7G file costs ~90G of "Real Mem". Every assertion here
    is over a fixture log; no model is loaded and no process is measured.
    """

    def test_one_load_is_one_segment_split_by_backend(self):
        """`CPU_Mapped` is the mapped half and `MTL0_Mapped` is the resident half, and the
        difference between them is the whole question.

        Mutation: sum the two lines, and the number that comes out is the file size again,
        which is the answer that was already wrong.
        """
        got = parse_load_log(WEIGHTS_LOG)
        [one] = got.segments
        assert one.kind == "target"
        assert one.model_file == "thornfield-8B-Q4_K_M.gguf"
        assert one.buffers == (("CPU_Mapped", 1024 * MIB), ("MTL0_Mapped", 4096 * MIB))
        assert one.gpu == 4096 * MIB
        assert one.cpu == 1024 * MIB
        assert one.total == 5120 * MIB
        assert got.weights_gpu == 4096 * MIB
        assert got.weights_cpu == 1024 * MIB

    def test_the_compute_buffer_line_is_not_read_as_a_weights_buffer(self):
        """`sched_reserve: Metal compute buffer size` and `load_tensors: MTL0_Mapped model
        buffer size` are one word apart. Mutation: match on 'buffer size', and every
        model's weights grow by its compute buffers."""
        got = parse_load_log(WEIGHTS_LOG)
        assert got.compute == 304 * MIB
        assert got.weights_gpu + got.weights_cpu == 5120 * MIB

    def test_the_offload_line_is_kept_and_layers_left_behind_are_named(self):
        """`offloaded 30/32 layers to GPU` is two layers being paged, and a person looking
        at a memory figure that is lower than expected wants to be told which.

        Mutation: keep only the count, and 30/32 is indistinguishable from 32/32.
        """
        [one] = parse_load_log(WEIGHTS_LOG).segments
        assert (one.offloaded, one.layers) == (30, 32)
        assert not one.output_on_gpu
        assert "2 of 32 layers past --n-gpu-layers" in one.why_cpu()
        assert "the output layer" in one.why_cpu()

    def test_a_tensor_the_backend_declined_is_quoted_back(self):
        """llama.cpp names it: `tensor 'output.weight' (q6_K) (and 3 others) cannot be used
        with preferred buffer type Metal, using CPU instead`. Mutation: drop it, and the
        answer to "which tensors" is a shrug."""
        [one] = parse_load_log(WEIGHTS_LOG).segments
        assert any("output.weight" in said and "q6_K" in said for said in one.declined)
        assert "3 others" in one.why_cpu()

    def test_the_type_mixture_is_kept_because_that_is_where_a_missing_kernel_lives(self):
        """A `Q4_K_M` is q4_K and q6_K and f32, and the minority types are the ones a
        backend declines. Mutation: ignore them, and the listing cannot say what of."""
        [one] = parse_load_log(WEIGHTS_LOG).segments
        assert one.types == (("f32", 65), ("q4_K", 200), ("q6_K", 26))

    def test_a_target_a_draft_head_and_a_projector_are_three_segments_in_load_order(self):
        """Three models arrive and each prints its own lines. Kept apart, and in the order
        they loaded, because "how big is it" has a different answer for each.

        Mutation: one segment for the lot, and the target is charged for the projector.
        """
        got = parse_load_log(THREE_LOG)
        assert [one.kind for one in got.segments] == ["target", "draft", "mmproj"]
        target, draft, projector = got.segments
        assert (target.gpu, target.cpu) == (2048 * MIB, 512 * MIB)
        assert (draft.gpu, draft.cpu) == (48 * MIB, 16 * MIB)
        assert draft.model_file == "mtp-quillhaven-E2B.gguf"
        assert projector.model_file == "mmproj-quillhaven-BF16.gguf"

    def test_a_projector_reports_one_total_and_the_backend_it_chose(self):
        """mtmd's reader prints `model size: 256.00 MiB` and `CLIP using Metal backend`,
        never a line per buffer. Mutation: expect llama.cpp's format, and a multimodal
        server's projector is invisible in the totals."""
        projector = parse_load_log(THREE_LOG).segments[-1]
        assert projector.buffers == (("Metal", 256 * MIB),)
        assert projector.gpu == 256 * MIB and projector.cpu == 0

    def test_the_totals_are_over_every_model_the_load_brought_in(self):
        got = parse_load_log(THREE_LOG)
        assert got.weights_gpu == (2048 + 48 + 256) * MIB
        assert got.weights_cpu == (512 + 16) * MIB

    def test_the_targets_cache_is_still_the_only_cache_read(self):
        """Adding the weights did not change which model's KV numbers are the record's.

        Mutation: read the last segment's cache, and an 8B model reports the head's.
        """
        got = parse_load_log(THREE_LOG)
        assert got.per_token == 256 * MIB // 32768
        assert got.model_file == "quillhaven-E2B-it-qat-UD-Q4_K_XL.gguf"

    def test_a_load_that_explains_nothing_says_nothing_rather_than_guessing(self):
        """Every layer offloaded, the output offloaded, no declined tensor: llama.cpp has
        not said why anything is mapped, so neither does this. Mutation: invent a reason,
        and a person is confidently told the wrong tensor."""
        target = parse_load_log(THREE_LOG).segments[0]
        assert target.why_cpu() == ""

    def test_a_log_with_no_load_tensors_lines_has_no_segments(self):
        """Older builds, and a log at the server's own verbosity. Mutation: fabricate an
        empty segment, and `weights_gpu` reads 0 as "none of it is on the GPU"."""
        assert parse_load_log(DENSE_LOG).segments == ()
        assert parse_load_log(DENSE_LOG).weights_gpu == 0


class TestTheDraftsOwnCache:
    """A draft head keeps a second KV cache at the target's context. It is a cost per slot
    like the model's own, and a person choosing whether to serve a head is choosing it."""

    def test_a_second_cache_over_the_whole_context_costs_per_token(self):
        got = parse_load_log(SPARSE_LOG)
        # 816 MiB over 32768 cells and 2 streams, plus 306 MiB the same way
        assert got.per_token == (816 * MIB) // (32768 * 2) + (306 * MIB) // (32768 * 2)
        assert got.per_seq == (900 * MIB) // 2, "only the recurrent state is per sequence"
        assert got.swa_cells == 0, "a cache at the full context is not a sliding window"

    def test_a_sliding_window_is_still_charged_per_sequence(self):
        got = parse_load_log(ISWA_LOG)
        assert got.swa_cells == 1536
        assert got.per_seq == 24 * MIB

    def test_the_heads_cache_is_read_apart_from_the_models(self):
        bare, drafted = parse_load_log(SPARSE_LOG), parse_load_log(SPARSE_DRAFTED_LOG)
        assert drafted.per_token == bare.per_token, "the target's own cache is unchanged"
        assert drafted.draft_per_token == (128 * MIB) // (32768 * 2)
        assert drafted.draft_cache_type == "f16"
        assert drafted.draft_kv_layers == 1
        assert bare.draft_per_token == 0 and bare.draft_cache_type == ""

    def test_a_slot_pays_the_heads_cache_as_well(self):
        drafted = Fit.of(parse_load_log(SPARSE_DRAFTED_LOG), model="m.gguf",
                         weights=90 * GIB, room=110 * GIB, context=32768, parallel=2,
                         spec="draft-mtp")
        bare = Fit.of(parse_load_log(SPARSE_LOG), model="m.gguf", weights=90 * GIB,
                      room=110 * GIB, context=32768, parallel=2)
        assert drafted.draft_cost(32768) == drafted.draft_per_token * 32768
        assert drafted.cost(32768) - bare.cost(32768) == drafted.draft_cost(32768)
        assert drafted.longest(1) < bare.longest(1), "the head takes context from a slot"

    def test_the_head_is_named_in_the_block_rather_than_folded_in(self):
        drafted = Fit.of(parse_load_log(SPARSE_DRAFTED_LOG), model="m.gguf",
                         weights=90 * GIB, room=110 * GIB, context=32768, parallel=2,
                         spec="draft-mtp")
        said = render([drafted], [32768])
        assert "the draft head keeps its own cache" in said
        assert "f16" in said
        assert "of which the head" in said

    def test_a_record_keeps_the_two_caches_apart_when_it_is_written_and_read(self):
        drafted = Fit.of(parse_load_log(SPARSE_DRAFTED_LOG), model="m.gguf",
                         weights=90 * GIB, room=110 * GIB, context=32768, parallel=2,
                         spec="draft-mtp")
        back = Fit.from_dict(drafted.as_dict())
        assert back.draft_per_token == drafted.draft_per_token
        assert back.draft_cache_type == "f16"
        assert back.key[-1] == "f16", "two heads' cache types are two records, not one"
