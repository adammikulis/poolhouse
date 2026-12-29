"""Tests of src/poolhouse/serve/tablestate.py: the bytes of a served model's lookup table, what the server maps from the file and
what is in memory now -- `_within` counting runs over one range, `measure` reading a real GGUF header, and `lines` wording the result
for the screen.

The model files here are real: written with the `gguf` package into `tmp_path` and read back by the module, so a `None` from `measure`
is a header that names no table and a number is the size the header holds. No server is started and nothing is faked: `pid=None` is the
real "no server process is on record" case, and the one test that passes a live `pid` passes this very process, which maps nothing of
the file -- so what the module reads is the OS's own answer for a process that really exists and really holds none of the file.
"""

from __future__ import annotations

import os

import numpy as np
from gguf import GGUFWriter

from poolhouse.serve.tablestate import Table, _within, lines, measure
from poolhouse.serve.tensors import tensors_by_shard

MIB = 1024 * 1024


def test_within_of_no_runs_counts_nothing_of_the_range():
    assert _within([], 100, 300) == 0
    assert _within((), 0, 4096) == 0


def test_within_counts_a_run_whole_when_it_sits_inside_the_range():
    assert _within([(100, 300)], 0, 1000) == 200


def test_within_keeps_the_run_of_one_byte_that_fills_the_range():
    assert _within([(0, 8)], 0, 8) == 8


def test_within_counts_nothing_of_a_run_that_only_touches_the_ends_of_the_range():
    assert _within([(300, 400)], 100, 300) == 0
    assert _within([(0, 100)], 100, 300) == 0


def test_within_cuts_a_run_that_starts_before_the_range_to_where_the_range_starts():
    assert _within([(-50, 250)], 100, 300) == 150
    assert _within([(-50, 1000)], 100, 300) == 200


def test_within_cuts_a_run_that_ends_after_the_range_to_where_the_range_ends():
    assert _within([(250, 900)], 100, 300) == 50
    assert _within([(-100, 900)], 100, 300) == 200


def test_within_counts_overlapping_and_repeated_runs_once():
    assert _within([(100, 300), (100, 300)], 0, 1000) == 200
    assert _within([(100, 250), (200, 400)], 0, 1000) == 300


def test_within_adds_runs_that_do_not_overlap():
    assert _within([(0, 100), (300, 400)], 0, 1000) == 200


def test_within_gives_the_same_for_runs_in_any_order():
    runs = [(-100, 120), (100, 250), (600, 900), (240, 260)]

    assert _within(runs, 0, 1000) == _within(list(reversed(runs)), 0, 1000)
    assert _within(runs, 0, 1000) == 560


def test_lines_say_nothing_of_a_model_with_no_table():
    assert lines(None) == []


def test_lines_name_the_size_of_the_table_and_the_share_of_each_reading():
    found = lines(Table(3 * MIB, mapped=3 * MIB // 2, resident=3 * MIB // 4))

    assert found == ["  table    3.0M lookup table in the model file",
                     "           mapped from disk by the server: 1.5M of it (50.0%)",
                     "           in memory now: 768.0K of it (25.0%)"]


def test_lines_write_a_share_to_one_decimal():
    # 1 of 3 is a third, 2 of 7 two sevenths: each share is written with one decimal, 33.3% and
    # 28.5%, not 33.33% or 33%
    found = lines(Table(21, mapped=7, resident=6))

    assert "7B of it (33.3%)" in found[1]
    assert "6B of it (28.5%)" in found[2]


def test_lines_say_unmeasured_with_the_reason_each_reading_carries():
    found = lines(Table(1024, mapped=None, resident=None, mapped_unmeasured="no server process is on record",
                        resident_unmeasured="this system has no such reading"))

    assert found == ["  table    1.0K lookup table in the model file",
                     "           mapped from disk by the server: unmeasured: no server process is on record",
                     "           in memory now: unmeasured: this system has no such reading"]


def test_lines_write_no_share_when_one_reading_is_measured_and_the_other_is_not(tmp_path):
    # the two readings are worded apart: a number beside one and the reason for the other, never one share standing for both
    made = tmp_path / "tabled.gguf"
    write_gguf(made, [("per_layer_token_embd.weight", (64, 64))])
    found = measure(made, os.getpid())   # this process really exists and maps nothing of the file

    assert found is not None
    said = lines(found)
    assert said[0] == "  table    16.0K lookup table in the model file"
    assert said[1].endswith("mapped from disk by the server: 0B of it (0.0%)")
    assert said[2].endswith("in memory now: 16.0K of it (100.0%)")


def test_a_gguf_whose_header_names_a_table_is_measured_off_its_header(tmp_path):
    made = tmp_path / "tabled.gguf"
    write_gguf(made, [("token_embd.weight", (16, 16)), ("per_layer_token_embd.weight", (64, 64))])
    found = measure(made, None)
    named = [(one.name, one.bytes) for one in table_tensors(made)]

    assert named == [("token_embd.weight", 1024), ("per_layer_token_embd.weight", 16384)]
    assert found is not None
    assert found.bytes == 16384


def test_measure_with_no_server_process_on_record_says_so_and_measures_what_is_in_memory(tmp_path):
    made = tmp_path / "tabled.gguf"
    write_gguf(made, [("per_layer_token_embd.weight", (64, 64))])
    found = measure(made, None)

    assert found is not None
    assert found.bytes == 64 * 64 * 4
    assert found.mapped is None
    assert found.mapped_unmeasured == "no server process is on record"
    assert found.resident is not None and 0 <= found.resident <= found.bytes
    assert found.resident_unmeasured == ""


def test_measure_of_a_path_with_no_file_returns_none(tmp_path):
    assert measure(tmp_path / "nothing.gguf", None) is None


def test_measure_of_a_file_that_is_not_a_gguf_returns_none(tmp_path):
    made = tmp_path / "not-a-model.gguf"
    made.write_bytes(b"this is not a GGUF file")

    assert measure(made, None) is None


def test_measure_of_a_gguf_with_no_table_tensor_returns_none(tmp_path):
    made = tmp_path / "no-table.gguf"
    write_gguf(made, [("token_embd.weight", (16, 16)), ("blk.0.attn_q.weight", (16, 16))])
    found = measure(made, None)

    assert found is None
    assert [one.role for one in table_tensors(made)] == ["embedding", "attention"]


def write_gguf(path, tensors):
    """A real, small GGUF at ``path``, each tensor an F32 block of the given shape."""
    writer = GGUFWriter(str(path), "llama")
    for name, shape in tensors:
        writer.add_tensor(name, np.zeros(shape, dtype=np.float32))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()
    return path


def table_tensors(path):
    """What the header of ``path`` names, as the module reads it."""
    return [one for _shard, held in tensors_by_shard(path) for one in held]

