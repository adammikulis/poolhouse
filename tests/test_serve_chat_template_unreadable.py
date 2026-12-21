"""A model's chat template, with the guards that refuse Claude Code lifted."""

import importlib
import sys
from pathlib import Path

import pytest

from poolhouse.serve import chat_template

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import broad_excepts  # noqa: E402


def broad_in(name):
    return [f.line for f in broad_excepts.find(ROOT) if str(f.path).replace("\\", "/").endswith(name)]


def test_chat_template_and_determinism_have_no_broad_except_and_no_mark_for_one():
    for name in ("poolhouse/serve/chat_template.py", "poolhouse/backend/determinism.py"):
        assert broad_in(name) == []
        assert "BLE001" not in (ROOT / "src" / name).read_text(encoding="utf-8")


# The four cases the job names: real files in tmp_path, no mock. These pass before the
# narrowing too -- they prove the narrow tuples cover every way a real unreadable file fails.
# exempt: test_the_four_unreadable_ways_give_no_template_and_no_context: behaviour pinned before a narrowing

GGUF_HEAD = b"GGUF" + (3).to_bytes(4, "little")


def test_the_four_unreadable_ways_give_no_template_and_no_context(tmp_path):
    from poolhouse.serve.chat_template import template_of, trained_context

    missing = tmp_path / "no_such_file.gguf"
    empty = tmp_path / "empty.gguf"
    empty.write_bytes(b"")
    random = tmp_path / "random.gguf"
    random.write_bytes(bytes(range(256)) * 64)
    cut_short = tmp_path / "cut_short.gguf"
    cut_short.write_bytes(GGUF_HEAD)

    assert template_of(missing) == ""
    assert template_of(empty) == ""
    assert template_of(random) == ""
    assert template_of(cut_short) == ""
    assert trained_context(missing) == 0
    assert trained_context(empty) == 0
    assert trained_context(random) == 0
    assert trained_context(cut_short) == 0


@pytest.mark.parametrize("raised", [TypeError, OverflowError, MemoryError])
def test_a_header_with_impossible_values_gives_no_context(monkeypatch, raised):
    def refuses(path):
        raise raised("a readable header with a bad value")

    monkeypatch.setattr(importlib.import_module("poolhouse.serve.layout"), "layout", refuses)
    assert chat_template.trained_context("model.gguf") == 0
