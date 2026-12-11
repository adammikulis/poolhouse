"""Tests for chat_template.py and determinism.py handling of unreadable files."""

import struct
from pathlib import Path

import pytest

from poolhouse.serve.chat_template import template_of, trained_context


def test_template_of_handles_missing_file(tmp_path):
    """A path that does not exist gives empty template and zero context."""
    missing = tmp_path / "does_not_exist.gguf"
    assert template_of(missing) == ""
    assert trained_context(missing) == 0


def test_template_of_handles_empty_file(tmp_path):
    """An empty file gives empty template and zero context."""
    empty = tmp_path / "empty.gguf"
    empty.write_bytes(b"")
    assert template_of(empty) == ""
    assert trained_context(empty) == 0


def test_template_of_handles_random_bytes(tmp_path):
    """A file of random bytes gives empty template and zero context."""
    random_file = tmp_path / "random.gguf"
    random_file.write_bytes(b"\x00\x01\x02\x03\x04\x05\x06\x07" * 10)
    assert template_of(random_file) == ""
    assert trained_context(random_file) == 0


def test_template_of_handles_truncated_gguf(tmp_path):
    """A GGUF cut short after magic and version gives empty template and zero context."""
    truncated = tmp_path / "truncated.gguf"
    # Write GGUF magic and version 3 (little-endian), but cut it short
    header = b"GGUF" + struct.pack("<I", 3)
    truncated.write_bytes(header)
    assert template_of(truncated) == ""
    assert trained_context(truncated) == 0


def test_chat_template_and_determinism_have_no_broad_except_and_no_mark_for_one():
    from pathlib import Path
    import sys

    ROOT = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(ROOT / "scripts"))

    from gates import broad_excepts

    def broad_in(name):
        return [f.line for f in broad_excepts.find(ROOT) if str(f.path).replace("\\", "/").endswith(name)]

    for name in ("poolhouse/serve/chat_template.py", "poolhouse/backend/determinism.py"):
        assert broad_in(name) == []
        assert "BLE001" not in (ROOT / "src" / name).read_text(encoding="utf-8")
