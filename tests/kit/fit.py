"""Sizes, the `fit` command and a records file, for the tests of `poolhouse.serve.fit`."""

from __future__ import annotations

import json
from pathlib import Path

from poolhouse.serve.fit import Fit

MIB = 1024 * 1024
GIB = 1024 ** 3


def run_fit(*argv: str) -> int:
    from poolhouse.serve.cli import main

    return main(["fit", *argv])


def keep(path: Path, *fits: Fit) -> None:
    """``fits`` as the whole of a records file."""
    path.write_text(json.dumps([one.as_dict() for one in fits]), encoding="utf-8")
