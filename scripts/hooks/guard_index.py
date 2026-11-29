"""The edit guard's function index: a file is parsed again only when its content changes, and a new checkout
takes the rows it can from another one's index."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import os
import sys
import time
from pathlib import Path

KEPT_DAYS = 14
"""An index nobody has written for this long is deleted; an edit of that checkout would make it again."""


def cache_file(root: Path) -> Path:
    """The index of this checkout: one JSON line per source file, a later line replacing an earlier one."""
    home = Path(os.environ.get("POOLHOUSE_GUARD_CACHE") or "~/.poolhouse/guard").expanduser()
    return home / (hashlib.sha256(str(root).encode()).hexdigest()[:16] + ".jsonl")


def params(fn) -> int:
    """How many parameters a function takes."""
    args = fn.args
    return (len(args.posonlyargs) + len(args.args) + len(args.kwonlyargs)
            + bool(args.vararg) + bool(args.kwarg))


def rules_of(dup) -> str:
    """What a row depends on besides its file: the detector, this module and the Python that parses."""
    seen = hashlib.sha256(repr(sys.version_info[:2]).encode())
    for source in (dup.__file__, __file__):
        seen.update(Path(source).read_bytes())
    return seen.hexdigest()[:16]


def parse_rows(text: str, where: str, dup) -> dict:
    """`bodies` (`[sig, line, name, statements]`) and top-level `defs` (`[name, line, params]`) of one file."""
    bodies = [[sig, entry.line, entry.name, entry.statements]
              for entry, sig in dup.functions_in(text, where)]
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {"bodies": bodies, "defs": []}
    return {"bodies": bodies,
            "defs": [[node.name, node.lineno, params(node)] for node in tree.body
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]}


def read_index(path: Path, rules: str) -> tuple[dict[str, dict], int]:
    """The rows by file that these rules wrote, and the number of lines held; an unreadable line is left out."""
    held: dict[str, dict] = {}
    try:
        lines = path.read_bytes().splitlines()
    except OSError:
        return held, 0
    for line in lines:
        try:
            row = json.loads(line)
            if row["rules"] == rules and {"stamp", "digest", "bodies", "defs"} <= row.keys():
                held[row["where"]] = row
        except (ValueError, KeyError, TypeError):
            continue
    return held, len(lines)


def modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def borrowed(own: Path, rules: str) -> dict[str, dict]:
    """The rows of the most recently written other checkout's index that these rules wrote."""
    for other in sorted(own.parent.glob("*.jsonl"), key=modified, reverse=True):
        if other != own and (held := read_index(other, rules)[0]):
            return held
    return {}


def refreshed(path: Path, where: str, earlier: tuple, rules: str, dup) -> dict:
    """The row of a file whose stamp moved: kept or borrowed when the content matches, else parsed."""
    stat = path.stat()
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    for known in earlier:
        if known and known["digest"] == digest:
            rows = {"bodies": known["bodies"], "defs": known["defs"]}
            break
    else:
        rows = parse_rows(raw.decode("utf-8"), where, dup)
    return {"rules": rules, "where": where, "stamp": [stat.st_mtime_ns, stat.st_size],
            "digest": digest, **rows}


def prune(home: Path, keep: Path) -> None:
    """Delete the indexes in `home` that nobody has written for `KEPT_DAYS`."""
    cutoff = time.time() - KEPT_DAYS * 86400
    for old in home.glob("*.json*"):
        if old != keep and modified(old) < cutoff:
            with contextlib.suppress(OSError):
                old.unlink()


def save(own: Path, rows: dict[str, dict], changed: list[dict], lines: int) -> None:
    """Append the changed rows; write the whole index when it is new or mostly replaced lines."""
    def text(some) -> str:
        return "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in some)

    new = not own.exists()
    own.parent.mkdir(parents=True, exist_ok=True)
    if not new and lines and lines + len(changed) <= len(rows) + max(64, len(rows) // 4):
        with own.open("a", encoding="utf-8") as out:
            out.write(text(changed))
        return
    half = own.with_name(f"{own.name}.{os.getpid()}.tmp")
    half.write_text(text(rows.values()), encoding="utf-8")
    half.replace(own)
    if new:
        prune(own.parent, own)


def index_for(root: Path, dup) -> dict:
    """`{"bodies": {signature: [entry...]}, "defs": {name: [where...]}}` for the tree."""
    own, rules = cache_file(root), rules_of(dup)
    held, lines = read_index(own, rules)
    spare = {} if held else borrowed(own, rules)
    rows: dict[str, dict] = {}
    changed: list[dict] = []
    for path in dup.python_files(root):
        where = str(path.relative_to(root))
        row = held.get(where)
        try:
            stat = path.stat()
            if row is None or row["stamp"] != [stat.st_mtime_ns, stat.st_size]:
                row = refreshed(path, where, (row, spare.get(where)), rules, dup)
                changed.append(row)
        except (OSError, UnicodeDecodeError):
            continue
        rows[where] = row
    if changed:
        with contextlib.suppress(OSError):
            save(own, rows, changed, lines)
    bodies: dict[str, list] = {}
    defs: dict[str, list] = {}
    for where, row in rows.items():
        for sig, line, name, statements in row["bodies"]:
            bodies.setdefault(sig, []).append([where, line, name, statements])
        for name, line, count in row["defs"]:
            defs.setdefault(name, []).append([where, line, count])
    return {"bodies": bodies, "defs": defs}
