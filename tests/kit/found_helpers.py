"""Shared `_found` helper for gate tests: write source, call the gate, return details."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gates import Finding


def found(
    tmp_path: Path,
    source: str,
    gate_find: Callable[[Path], list[Finding]],
    *,
    name: str = "one.py",
    subdir: str = "src/poolhouse",
) -> list[str]:
    """Write source under tmp_path/<subdir>/<name>, call gate_find, return finding details."""
    where = tmp_path / subdir / name
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(source, encoding="utf-8")
    return [f.detail for f in gate_find(tmp_path)]