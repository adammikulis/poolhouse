"""Files over the line limit."""

from __future__ import annotations

from pathlib import Path

from . import Finding
from ._perfile import finder
from ._util import read

NAME = "deep-files"
OWNER = ""
INCREMENTAL = True
ROOTS = ("src/poolhouse",)
LIMIT = 1000
WARN = 900
HARD = True


def describe() -> str:
    return (f"A file over {LIMIT} lines; it holds more than one job. "
            "Split it into a module per job. There is no allowance: the limit is the limit.")


def scan(path: Path, where: str) -> list[Finding]:
    lines = len(read(path).splitlines())
    return [Finding(where, 1, f"{lines} lines")] if lines > LIMIT else []


find = finder(ROOTS, scan)


def notes(root: Path) -> list[str]:
    """The files past `WARN` lines and not yet over the limit: a warning, counted against nothing."""
    near = sorted((len(read(path).splitlines()), path.relative_to(root).as_posix())
                  for top in ROOTS for path in (root / top).rglob("*.py"))
    near = [f"    {where}: {lines} lines" for lines, where in reversed(near) if WARN < lines <= LIMIT]
    return [f"{NAME}: {len(near)} file(s) over {WARN} lines; the limit is {LIMIT}", *near] if near else []
