"""Audit helpers for reading authority audit logs."""

from __future__ import annotations

import json
from pathlib import Path


def audit_from_file(path: Path) -> list[dict]:
    """Read audit rows from a JSONL file path."""
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def audit_from_caller(event: str) -> list[dict]:
    """Get filtered audit rows from caller.audit_rows() for a specific event."""
    from poolhouse import caller
    return [r for r in caller.audit_rows() if r["event"] == event]
