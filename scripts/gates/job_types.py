"""A class named Job: one job type is the target, so every class beyond the first is a duplicate."""

from __future__ import annotations

import ast
from pathlib import Path

from . import Finding
from ._perfile import finder
from ._util import parse

NAME = "job-types"
OWNER = "docs/design-job-rename.md"
INCREMENTAL = True
ROOTS = ("src/poolhouse",)
TARGET = 1
"""The classes named Job there may be at the end of the rename (J10): `poolhouse.jobs.Job`."""


def describe() -> str:
    return (f"A class named Job under src/poolhouse. A job is one record with a kind, and the target is {TARGET} class "
            "(`poolhouse.jobs.Job`); the count may only fall to it (docs/design-job-rename.md).")


def scan(path: Path, where: str) -> list[Finding]:
    tree = parse(path)
    if tree is None:
        return []
    return [Finding(where, node.lineno, "class Job") for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == "Job"]


find = finder(ROOTS, scan)
