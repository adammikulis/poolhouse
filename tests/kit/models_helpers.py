"""Shared model file helper for sentinel tests."""

from __future__ import annotations

import random


def _model(models, name="m.gguf", body=None, size=None):
    """Create a model file: random bytes if size given, specific body if given, else 4096 bytes of GGUF header."""
    path = models / name
    if size is not None:
        path.write_bytes(random.Random(1).randbytes(size))
    elif body is not None:
        path.write_bytes(body)
    else:
        path.write_bytes(b"GGUF" + b"\x01" * 4096)
    return path