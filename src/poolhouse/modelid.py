"""The model an agent runs: its id string, the harness, how sure the record is, and the standard model."""

from __future__ import annotations

import re

__all__ = ["CLAIMED", "INHERITED", "STANDARD_BUILD", "STANDARD_FILE", "STANDARD_MODEL", "UNKNOWN", "VERIFIED",
           "clean_harness", "clean_model", "describe", "safe"]

STANDARD_MODEL = "Qwen4-35B-A3B"
"""The standard testing LLM (owner's order 2026-12-11), by any of its quants: what live proof, the backlog runner and a coding agent run on. It is
named here and nowhere else in the code; it shares the `qwen4exp` architecture with Flash-Next, so a name, not an architecture, tells them apart."""
STANDARD_BUILD = f"{STANDARD_MODEL}-UD-Q6_K_XL"
"""The quant of `STANDARD_MODEL` asked for when one has to be named (`unsloth/Qwen4-35B-A3B-GGUF`, two shards, its draft head inside)."""
STANDARD_FILE = f"{STANDARD_BUILD}-00001-of-00002.gguf"
"""The first shard of `STANDARD_BUILD`, as a command line or a loader names it."""
VERIFIED, CLAIMED, INHERITED = "verified", "claimed", "inherited"
UNKNOWN = "model unknown"
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,79}$")
HARNESS = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")


def clean_model(text: str) -> str:
    """``text`` as a model id; ValueError for anything outside A-Z a-z 0-9 . _ - : / + @ or over 80."""
    if not MODEL.fullmatch(text):
        raise ValueError("a model id is 1-80 characters from A-Z a-z 0-9 . _ - : / + @, "
                         "starting with a letter or digit")
    return text


def clean_harness(text: str) -> str:
    """``text`` as a harness name (a-z 0-9 . _ -, up to 40); empty stays empty."""
    if text and not HARNESS.fullmatch(text):
        raise ValueError("a harness name is up to 40 characters from a-z 0-9 . _ -")
    return text


def safe(model: str) -> str:
    """``model`` when it is a model id, else empty: the node keeps any clean line a session claims, a reader shows only ids."""
    return model if MODEL.fullmatch(model) else ""


def describe(model: str, state: str) -> str:
    """``model, state`` for a header, or ``model unknown``."""
    shown = safe(model)
    return f"{shown}, {state}" if shown else UNKNOWN
