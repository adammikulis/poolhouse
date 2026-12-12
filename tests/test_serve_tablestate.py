"""What `poolhouse-serve status` says of a served model's lookup table: how much of it the file holds, how much the server maps
from it and how much is in memory now, each measured or said to be unmeasured.

The bytes counted are the module's own arithmetic (`_within`), the words the screen gets are `lines`, and the reading off a GGUF header
is `measure`. The files here are real ones -- a small GGUF written with the `gguf` writer and files that are not GGUF at all.
"""

from __future__ import annotations

import struct
from pathlib import Path

import gguf
import numpy as np

from poolhouse.serve.tablestate import Table, _within, lines, measure
from poolhouse.serve.tensors import _TABLE_NAMES, Tensor

ROWS, COLS = 3, 5
BYTES = ROWS * COLS * 4   # f32: four bytes a value


def written(tmp_path: Path, name: str, *entries: tuple[str, int, int]) -> Path:
    """A real, small GGUF naming ``entries`` as ``(name, rows, columns)`` of f32."""
    path = tmp_path / name
    writer = gguf.GGUFWriter(str(path), "llama")
    writer.add_embedding_length(8)
    writer.add_block_count(1)
    for tensor, rows, columns in entries:
        writer.add_tensor(tensor, np.zeros((rows, columns), dtype=np.float32))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()
    return path


def test_a_file_with_nothing_in_it_counts_no_bytes():
    assert _within([], 0, 4096) == 0


def test_a_run_inside_the_range_counts_every_byte_of_it():
    assert _within([(100, 300)], 0, 1000) == 200


def test_a_run_that_reaches_past_the_range_is_cut_to_it():
    assert _within([(-50, 5000)], 0, 1000) == 1000


def test_overlapping_runs_count_the_bytes_they_share_once():
    assert _within([(0, 600), (400, 900)], 0, 1000) == 900


def test_a_run_repeated_counts_its_bytes_once():
    assert _within([(100, 300), (100, 300)], 0, 1000) == 200


def test_runs_that_do_not_touch_add_their_bytes():
    assert _within([(0, 100), (400, 600)], 0, 1000) == 300


def test_runs_given_out_of_order_count_the_same_as_in_order():
    assert _within([(700, 900), (0, 100), (300, 400)], 0, 1000) == 400


def test_a_table_with_nothing_measured_of_it_says_nothing():
    assert lines(None) == []


def test_a_measured_table_says_its_size_and_the_share_of_each_measurement_to_one_decimal():
    said = lines(Table(1024, mapped=256, resident=512))

    assert said == ["  table    1.0K lookup table in the model file",
                    "           mapped from disk by the server: 256B of it (25.0%)",
                    "           in memory now: 512B of it (50.0%)"]


def test_a_share_that_does_not_divide_is_said_to_one_decimal_and_rounded_down():
    assert "(66.6%)" in lines(Table(3, mapped=2, resident=2))[1]


def test_a_table_with_nothing_measured_of_it_says_unmeasured_with_the_reason_it_carries():
    said = lines(Table(1024, mapped=None, resident=None,
                       mapped_unmeasured="no server process is on record",
                       resident_unmeasured="this system has no such reading"))

    assert said == ["  table    1.0K lookup table in the model file",
                    "           mapped from disk by the server: unmeasured: no server process is on record",
                    "           in memory now: unmeasured: this system has no such reading"]


def test_a_path_that_is_not_there_measures_nothing_and_raises_nothing():
    assert measure(Path("/nonexistent/no-such-model-here.gguf"), None) is None


def test_a_file_that_is_not_a_gguf_measures_nothing_and_raises_nothing(tmp_path: Path):
    plain = tmp_path / "notes.gguf"
    plain.write_bytes(b"not a model file at all, only text " * 32)

    assert measure(plain, None) is None


def test_a_gguf_whose_header_claims_more_than_the_file_holds_measures_nothing(tmp_path: Path):
    cut = tmp_path / "cut.gguf"
    head = b"GGUF" + struct.pack("<IQQ", 3, 1, 0)          # version 3, one tensor, no pairs
    head += struct.pack("<Q", 4) + b"abcd"                  # its name
    head += struct.pack("<I", 2) + struct.pack("<QQ", 2, 2)  # its shape
    head += struct.pack("<IQ", 0, 0)                        # f32, at offset 0
    cut.write_bytes(head)

    assert measure(cut, None) is None


def test_a_gguf_with_no_table_tensor_measures_nothing(tmp_path: Path):
    plain = written(tmp_path, "plain.gguf", ("token_embd.weight", ROWS, COLS), ("blk.0.attn_q.weight", ROWS, COLS))

    assert measure(plain, None) is None


def test_a_gguf_with_a_table_tensor_measures_the_size_of_that_tensor_and_says_the_mapping_unmeasured(tmp_path: Path):
    model = written(tmp_path, "tabled.gguf", ("token_embd.weight", ROWS, COLS), (_TABLE_NAMES[0] + ".weight", ROWS, COLS))

    found = measure(model, None)

    assert found == Table(BYTES, None, BYTES, "no server process is on record", "")


def test_a_tensor_named_as_a_table_is_a_table_and_the_others_are_not():
    table, embedding = Tensor("blk.0.ngram.weight", "f32", (ROWS, COLS), BYTES), Tensor("token_embd.weight", "f32", (ROWS, COLS), BYTES)

    assert (table.role, embedding.role) == ("table", "embedding")
