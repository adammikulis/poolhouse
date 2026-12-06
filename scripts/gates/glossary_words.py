"""A word docs/glossary.md bans, in a place the allowlist does not name."""

from __future__ import annotations

from pathlib import Path

from . import Finding
from ._util import EVERYTHING
from ._vocabulary import scan

NAME = "glossary-words"
INPUTS = (EVERYTHING,)
OWNER = "docs/glossary.md"
HARD = True


def describe() -> str:
    return ("A word docs/glossary.md bans (pair, cluster, journal, mesh, seat, peer, a host or project board, "
            "a revoked device ...) outside `contracts/glossary-allowlist.toml`. Say the glossary's word; "
            "`scripts/nomenclature.py --dry-run` lists the rewrite.")


def find(root: Path) -> list[Finding]:
    """Every banned word left in a tracked text file of ``root`` that no allowlist entry covers."""
    return scan(root, lambda vocab, text, where: vocab.findings(text, where), lambda word, family: f"{word} ({family})")
