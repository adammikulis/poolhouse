"""A GGUF file with a real tensor table, or a gathered lookup table, without a model."""

from __future__ import annotations

import os
import struct
from pathlib import Path


def with_tensors(path: Path, metadata: dict,
                 tensors: list[tuple[str, int, tuple[int, ...]]]) -> Path:
    """A real GGUF with a real tensor table, built on `write_gguf`'s header.

    `write_gguf` writes the magic, the counts and the metadata block and stops -- nothing
    under test there reads a tensor. The tensor table is the next thing in the file, so it
    is appended here rather than written by a second GGUF writer: name, dimension count,
    the dimensions, the ggml type, the offset. No tensor *data* follows, because nothing
    reads any: the whole point of `fit --tensors` is that a file's shape is a header read.
    """
    write_gguf(path, metadata, tensor_count=len(tensors))
    body = b""
    for name, kind, shape in tensors:
        body += struct.pack("<Q", len(name.encode())) + name.encode()
        body += struct.pack("<I", len(shape))
        body += b"".join(struct.pack("<Q", int(d)) for d in shape)
        body += struct.pack("<I", int(kind)) + struct.pack("<Q", 0)
    with path.open("ab") as f:
        f.write(body)
    return path


# The ggml type numbers the fixtures below are written with, so a test says `IQ4_NL` rather
# than `20`. Straight out of ggml.h's enum.
F32, F16, Q4_K, Q8_0, IQ4_NL = 0, 1, 12, 8, 20

# One of each shape that matters, including a gathered lookup table of the kind that is 26% of Flash-Next.
TENSORS = [
    # a gathered n-gram table: the tensor that is paged a row at a time
    ("per_layer_token_embd.weight", IQ4_NL, (160, 4096)),
    ("blk.0.ffn_down_exps.weight", Q8_0, (256, 128, 4)),
    ("blk.0.attn_q.weight", Q4_K, (256, 256)),
    ("token_embd.weight", F16, (256, 512)),
    ("output_norm.weight", F32, (256,)),
]


def lookup_model(tmp_path: Path, name: str, *, table_rows: int, other: int) -> tuple[Path, int]:
    """A real GGUF header naming one gathered table of ``table_rows`` rows and a small
    attention tensor, its file extended (sparse, so nothing is written) to the size the
    header says plus ``other`` bytes of the rest of the weights. ``(path, table bytes)``."""
    path = with_tensors(tmp_path / name,
                        {"general.architecture": "llama", "llama.block_count": 4},
                        [("per_layer_token_embd.weight", IQ4_NL, (160, table_rows)),
                         ("blk.0.attn_q.weight", Q4_K, (256, 256))])
    table = 160 * table_rows // 32 * 18
    os.truncate(path, path.stat().st_size + table + other)
    return path, table


def write_gguf(path: Path, metadata: dict, *, tensor_count: int = 0) -> Path:
    """A real, minimal GGUF v3 file: magic, version, counts, one key/value pair per
    metadata item -- ints as uint32, floats as float32, strings as strings, a list as an
    array of its first element's kind -- and no tensors, because nothing under test reads
    them.

    It refuses a type it cannot write rather than coercing one: a copy that silently
    stringified everything let a test assert on a field the real reader would never
    have parsed.
    """

    def one(value: object) -> tuple[int, bytes]:
        if isinstance(value, bool):
            return 7, struct.pack("<?", value)
        if isinstance(value, int):
            return 4, struct.pack("<I", value)
        if isinstance(value, float):
            return 6, struct.pack("<f", value)
        if isinstance(value, str):
            encoded = value.encode()
            return 8, struct.pack("<Q", len(encoded)) + encoded
        if isinstance(value, (list, tuple)) and value:
            kinds = {one(v)[0] for v in value}
            if len(kinds) != 1:
                raise TypeError(f"an array holds one kind, not {sorted(kinds)}")
            body = b"".join(one(v)[1] for v in value)
            return 9, struct.pack("<I", kinds.pop()) + struct.pack("<Q", len(value)) + body
        raise TypeError(f"unsupported metadata type: {type(value)}")

    def kv(name: str, value: object) -> bytes:
        kind, body = one(value)
        return struct.pack("<Q", len(name.encode())) + name.encode() + struct.pack("<I", kind) + body

    body = (b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", tensor_count)
            + struct.pack("<Q", len(metadata)))
    for name, value in metadata.items():
        body += kv(name, value)
    path.write_bytes(body)
    return path
