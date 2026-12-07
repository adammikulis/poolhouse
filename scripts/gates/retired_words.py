"""A word the one-job rename retires, still used where its step has not landed: a count that only falls."""

from __future__ import annotations

from pathlib import Path

from . import Finding
from ._util import EVERYTHING
from ._vocabulary import scan

NAME = "retired-words"
INPUTS = (EVERYTHING,)
OWNER = "docs/design-job-rename.md"


def describe() -> str:
    return ("A word docs/glossary.md retires for the one-job rename (card, delegate, agent task, poolhouse-agent, "
            "poolhouse-jobs, scheduled, test, member and setup job, the job-state words) in a place "
            "`contracts/glossary-allowlist.toml` does not name. The count may only fall; each rename step in "
            "docs/design-job-rename.md removes its words and then sets `landed = true` in "
            "`contracts/glossary-rules.toml`, after which one use fails `glossary-words`.")


def find(root: Path) -> list[Finding]:
    """Every use of a retired word whose rename has not landed, in a tracked text file no allowlist entry covers."""
    return scan(root, lambda vocab, text, where: vocab.retired_hits(text, where, landed=False),
                lambda word, name: f"{word} ({name})")
