"""Files over the line limit."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from . import Finding
from ._perfile import each_file
from ._util import SKIP_DIRS, generated, read, rel

NAME = "deep-files"
OWNER = ""
INCREMENTAL = True
ROOTS = ("src/poolhouse", "tests", "scripts", "app")
SUFFIXES = (".py", ".rs", "")
BUILT = SKIP_DIRS | {"target"}
LIMIT = 1000
WARN = 900
HARD = True


def describe() -> str:
    return (f"A file over {LIMIT} lines; it holds more than one job. "
            "Split it into a module per job. There is no allowance: the limit is the limit.")


def covers(where: str, text: str) -> bool:
    """True when this repo-relative file holding this text is held to the limit."""
    path = PurePosixPath(where)
    top = next((r for r in ROOTS if where.startswith(f"{r}/")), "")
    if not top or BUILT & set(path.parts) or generated(where, text):
        return False
    if top == "app":
        return path.suffix == ".rs"
    return path.suffix == ".py" or (top == "scripts" and not path.suffix and text.startswith("#!"))


def candidates(root: Path) -> list[Path]:
    """The files under `ROOTS` that `covers` may hold, build output never entered."""
    out: list[Path] = []
    for top in ROOTS:
        for folder, folders, names in os.walk(root / top):
            folders[:] = [f for f in folders if f not in BUILT]
            out += [Path(folder, n) for n in names if Path(n).suffix in SUFFIXES]
    return sorted(out)


def scan(path: Path, where: str) -> list[Finding]:
    text = read(path)
    lines = len(text.splitlines())
    return [Finding(where, 1, f"{lines} lines")] if lines > LIMIT and covers(where, text) else []


def find(root: Path) -> list[Finding]:
    return each_file(root, candidates(root), scan)


def notes(root: Path) -> list[str]:
    """The files past `WARN` lines and not yet over the limit: a warning, counted against nothing."""
    sized = ((len(read(path).splitlines()), rel(path, root), path) for path in candidates(root))
    near = sorted(((lines, where) for lines, where, path in sized
                   if WARN < lines <= LIMIT and covers(where, read(path))), reverse=True)
    said = [f"    {where}: {lines} lines" for lines, where in near]
    return [f"{NAME}: {len(said)} file(s) over {WARN} lines; the limit is {LIMIT}", *said] if said else []
