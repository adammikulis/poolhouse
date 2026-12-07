"""The vocabulary checks of docs/glossary.md share one reader: `scripts/nomenclature.py`, loaded once."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from functools import cache
from pathlib import Path
from types import ModuleType

from . import Finding

SCRIPT = Path(__file__).resolve().parents[1] / "nomenclature.py"


@cache
def nomenclature() -> ModuleType:
    """The script that scans and rewrites a tree to the glossary's words."""
    spec = importlib.util.spec_from_file_location("nomenclature", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("nomenclature", module)
    spec.loader.exec_module(module)
    return module


def scan(root: Path, hits: Callable[[object, str, str], list[tuple[int, str, str]]],
         say: Callable[[str, str], str]) -> list[Finding]:
    """The findings of ``hits(vocabulary, text, path)`` over every tracked text file of ``root`` the allowlist does not exclude."""
    lib = nomenclature()
    vocab = lib.Vocabulary(root=root)
    out = []
    for where in lib.tracked(root):
        text = None if vocab.excluded(where) else lib.text_of(where, root)
        if text is not None:
            out += [Finding(where, line, say(word, name)) for line, word, name in hits(vocab, text, where)]
    return out
