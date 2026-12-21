#!/usr/bin/env python3
"""Find parallel systems and drift: what to collapse, and the files over or near their line limit.

    scripts/drift_scan.py [--root DIR] [--top N] [--json]
    scripts/drift_scan.py --name REGEX [--top N] [--json]
    scripts/drift_scan.py --delta BASE

Sections, each ranked and cut to ``--top``:

- ``over`` and ``near``: hand-written files over, or within 15 percent of, their limit (the ``deep-files`` limit for
  Python and Rust, ``deep-components`` for HTML, JavaScript and CSS). A file whose first line says it is generated is
  left out.
- ``names``: a top-level function or class written under one name in several modules with similar bodies, counted
  over every copy (``free_port`` in fifteen test files is one helper written fifteen times).
- ``similar``: groups of functions, of any size, whose normalised bodies are near each other (Jaccard of token
  shingles) under any names; the exact twins ``duplicate-bodies`` already refuses.
- ``shims``: a function whose whole body forwards its own arguments to one call, and a small module only one other
  module imports.
- ``constants``: an upper-case module constant copied with the same value into several modules, or one whose values
  have drifted apart (overlapping sets, a timeout in seconds set three ways).
- ``literals``: the same host, path, URL, setting name or tuning number written inline or as a constant in three or
  more modules: a setting that belongs in one place.
- ``entry_points``: the console scripts installed beside the ``poolhouse`` front door.

``--name REGEX`` reads the inverted index of the tree (every name, and each place it is set, ``X = 5``,
``f(x=5)`` or ``def f(x=5)``, with the value) for the names that match: how many times each is set and to which values.

``--delta BASE`` prints the lines added and removed since ``BASE`` (``git diff --numstat BASE...HEAD``). The report
refuses nothing; the gates do that.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.gates import deep_components, deep_files, duplicates

ROOTS = ("src/poolhouse", "scripts", "tests", "app")
CODE = {".py": deep_files.LIMIT, ".rs": deep_files.LIMIT,
        ".html": deep_components.LIMIT, ".js": deep_components.LIMIT, ".css": deep_components.LIMIT}
NEAR = 0.85
SKIP_PARTS = {"node_modules", "target", "dist", "build", "__pycache__", ".venv", "fixtures"}
GENERATED = re.compile(r"\b(generated|do not edit)\b", re.IGNORECASE)
PROTOCOL = {"main", "run", "describe", "find", "scan", "setup", "teardown", "fixture", "command", "cli", "parse_args",
            "build_parser", "register", "route", "handle", "apply", "check", "Finding", "Config", "Error", "State",
            "Options", "Result", "Request", "Response", "Handler"}
"""Names a module defines because a caller looks for them by that name: the same word, not the same code."""
FLOOR = 6
SHINGLE = 5
BANDS, ROWS = 12, 3
SIMILAR = 0.8
ALIKE = 0.5
"""Two definitions of one name count as one helper written twice from this similarity up."""
SHIM_LINES = 40
GATE_FIELDS = {"NAME", "OWNER", "INCREMENTAL", "HARD", "ROOTS", "LIMIT", "__all__"}
LITERAL_MODULES = 3
"""A value written in this many modules is a setting with no home; two may be a coincidence."""
LITERAL_ROOTS = ("src/poolhouse/", "scripts/")
SETTING = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$")
"""An environment or setting name such as ``POOLHOUSE_HOME``; ``PATH`` and ``POST`` are words, not settings."""
TUNING = {"timeout", "grace", "port", "interval", "poll", "wait", "retries", "attempts", "backoff", "ttl", "deadline",
          "limit", "max", "chunk", "budget", "slots", "ctx", "context", "threads", "workers", "batch", "idle"}
"""Words that make a number a setting someone may want to change in one place."""
UNITS = ("_S", "_MS", "_BYTES", "_MB", "_GB", "_SECONDS")


def code_files(root: Path) -> Iterator[Path]:
    for name in ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.suffix in CODE and path.is_file() and not SKIP_PARTS & set(path.relative_to(root).parts):
                yield path


def generated(text: str) -> bool:
    head = text.split("\n", 2)[:2]
    return any(GENERATED.search(line) for line in head)


def sizes(root: Path) -> tuple[list[dict], list[dict]]:
    over, near = [], []
    for path in code_files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        if generated(text):
            continue
        lines, limit = len(text.splitlines()), CODE[path.suffix]
        row = {"path": path.relative_to(root).as_posix(), "lines": lines, "limit": limit}
        if lines > limit:
            over.append(row)
        elif lines >= limit * NEAR:
            near.append(row)
    return (sorted(over, key=lambda r: -r["lines"]), sorted(near, key=lambda r: -r["lines"]))


def modules(root: Path) -> dict[str, ast.Module]:
    out = {}
    for path in code_files(root):
        if path.suffix != ".py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if generated(text):
            continue
        try:
            out[path.relative_to(root).as_posix()] = ast.parse(text)
        except SyntaxError:
            continue
    return out


def same_names(trees: dict[str, ast.Module]) -> list[dict]:
    where: dict[str, list[tuple[str, set[int]]]] = defaultdict(list)
    for path, tree in trees.items():
        imports = duplicates.module_imports(tree)
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            name = node.name
            if name.startswith("test_") or name.startswith("__") or name.lstrip("_") in PROTOCOL:
                continue
            body = _shingles(_tokens(node, imports)) if not isinstance(node, ast.ClassDef) else \
                _shingles([type(n).__name__ for n in ast.walk(node)])
            where[name].append((f"{path}:{node.lineno}", body))
    rows = []
    for name, places in where.items():
        if len(places) < 2 or len(places) > 80:
            continue
        alike = {i for i, (_, a) in enumerate(places) for j, (_, b) in enumerate(places)
                 if i != j and len(a & b) / len(a | b) >= ALIKE}
        if len(alike) > 1:
            rows.append({"name": name, "count": len(alike), "where": [places[i][0] for i in sorted(alike)]})
    return sorted(rows, key=lambda r: (-r["count"], r["name"]))


def _tokens(fn: ast.FunctionDef | ast.AsyncFunctionDef, imports: set[str]) -> list[str]:
    walker = duplicates._Normalise(duplicates._bound_names(fn), imports, loose=True)
    for stmt in duplicates._body(fn):
        walker.emit(stmt)
    return walker.out


def _shingles(tokens: list[str]) -> set[int]:
    return {int.from_bytes(hashlib.blake2b("\x1f".join(tokens[i:i + SHINGLE]).encode(), digest_size=8).digest())
            for i in range(max(1, len(tokens) - SHINGLE + 1))}


def _minhash(shingles: set[int]) -> list[int]:
    return [min((s * (2 * seed + 1) + seed) & 0xFFFFFFFFFFFFFFFF for s in shingles) for seed in range(BANDS * ROWS)]


def similar(trees: dict[str, ast.Module]) -> list[dict]:
    entries: list[tuple[str, int, str, set[int]]] = []
    for path, tree in trees.items():
        imports = duplicates.module_imports(tree)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("test_") \
                    and duplicates.statements(node) >= FLOOR:
                entries.append((path, node.lineno, node.name, _shingles(_tokens(node, imports))))
    buckets: dict[tuple[int, tuple[int, ...]], list[int]] = defaultdict(list)
    for number, entry in enumerate(entries):
        signature = _minhash(entry[3])
        for band in range(BANDS):
            buckets[band, tuple(signature[band * ROWS:(band + 1) * ROWS])].append(number)
    matches: dict[tuple[int, int], float] = {}
    for members in buckets.values():
        if len(members) > 50:
            continue
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if (a, b) in matches or (entries[a][0] == entries[b][0] and entries[a][1] == entries[b][1]):
                    continue
                left, right = entries[a][3], entries[b][3]
                score = len(left & right) / len(left | right)
                if SIMILAR <= score < 1.0:
                    matches[a, b] = score
    parent = list(range(len(entries)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in matches:
        parent[root(a)] = root(b)
    groups: dict[int, set[int]] = defaultdict(set)
    for a, b in matches:
        groups[root(a)].update((a, b))
    rows = [{"count": len(members), "score": round(min(s for (a, b), s in matches.items() if a in members), 2),
             "where": [f"{entries[i][0]}:{entries[i][1]} {entries[i][2]}" for i in sorted(members)]}
            for members in groups.values()]
    return sorted(rows, key=lambda r: (-r["count"], -r["score"], r["where"][0]))


def _forwards(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    body = duplicates._body(fn)
    if len(body) != 1 or fn.decorator_list:
        return None
    value = body[0].value if isinstance(body[0], (ast.Return, ast.Expr)) else None
    if not isinstance(value, ast.Call):
        return None
    params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs) if a.arg not in {"self", "cls"}]
    passed = [a.id for a in value.args if isinstance(a, ast.Name)] + \
             [k.value.id for k in value.keywords if isinstance(k.value, ast.Name)]
    if len(passed) != len(value.args) + len(value.keywords) or sorted(passed) != sorted(params):
        return None
    return ast.unparse(value.func)


def _dotted(path: str) -> str | None:
    if not path.startswith("src/") or not path.endswith(".py"):
        return None
    name = path[len("src/"):-len(".py")].replace("/", ".")
    return name.removesuffix(".__init__")


def _absolute(path: str, node: ast.ImportFrom) -> str | None:
    """The module an import names, with a relative one (``from . import x``) read against the importing file."""
    if node.level == 0:
        return node.module
    package = _dotted(path)
    if package is None:
        return None
    parts = package.split(".")
    if not path.endswith("__init__.py"):
        parts = parts[:-1]
    parts = parts[:len(parts) - (node.level - 1)] if node.level > 1 else parts
    return ".".join([*parts, node.module] if node.module else parts) or None


def shims(trees: dict[str, ast.Module], root: Path) -> list[dict]:
    rows = []
    importers: dict[str, set[str]] = defaultdict(set)
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    importers[alias.name].add(path)
            elif isinstance(node, ast.ImportFrom):
                module = _absolute(path, node)
                if module:
                    importers[module].add(path)
                    for alias in node.names:
                        importers[f"{module}.{alias.name}"].add(path)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                target = _forwards(node)
                if target:
                    rows.append({"kind": "function", "where": f"{path}:{node.lineno} {node.name}", "to": target})
    for path in trees:
        name = _dotted(path)
        if not name or path.endswith("__init__.py"):
            continue
        lines = len((root / path).read_text(encoding="utf-8", errors="replace").splitlines())
        users = {user for user in importers.get(name, set()) if user != path and not user.startswith("tests/")}
        if lines < SHIM_LINES and len(users) == 1:
            rows.append({"kind": "module", "where": f"{path} ({lines} lines)", "to": next(iter(users))})
    return rows


@dataclass(frozen=True)
class Setting:
    """One place a name is given a value: ``X = 5`` (module or function), ``f(x=5)``, ``def f(x=5)``."""

    name: str
    path: str
    line: int
    value: object
    """The literal value, or ``EXPR`` when it is computed."""
    kind: str
    """``module``, ``local``, ``keyword`` or ``default``."""

    @property
    def where(self) -> str:
        return f"{self.path}:{self.line}"


EXPR = "<expr>"


def _literal(node: ast.AST | None) -> object:
    try:
        return ast.literal_eval(node) if node is not None else EXPR
    except (ValueError, TypeError, SyntaxError, RecursionError, MemoryError):
        return EXPR


def index(trees: dict[str, ast.Module]) -> dict[str, list[Setting]]:
    """The inverted index of the tree: every name, and each place it is set and to what."""
    out: dict[str, list[Setting]] = defaultdict(list)
    for path, tree in trees.items():
        top = {id(node) for node in tree.body}

        def add(name: str, value: ast.AST | None, line: int, kind: str, path: str = path) -> None:
            out[name].append(Setting(name, path, line, _literal(value), kind))

        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        add(target.id, node.value, node.lineno, "module" if id(node) in top else "local")
            elif isinstance(node, ast.Call):
                for word in node.keywords:
                    if word.arg:
                        add(word.arg, word.value, node.lineno, "keyword")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args
                positional = [*args.posonlyargs, *args.args]
                defaulted = positional[len(positional) - len(args.defaults):]
                for arg, default in zip(defaulted, args.defaults, strict=True):
                    add(arg.arg, default, node.lineno, "default")
                for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
                    if default is not None:
                        add(arg.arg, default, node.lineno, "default")
    return out


def _hashable(value: object) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _overlap(values: list[object]) -> bool:
    sets = [set(v) for v in values if isinstance(v, (set, frozenset, tuple, list))
            and all(isinstance(x, (str, int, float)) for x in v)]
    return any(a & b and a != b for i, a in enumerate(sets) for b in sets[i + 1:])


def constants(names: dict[str, list[Setting]]) -> list[dict]:
    """A fact written twice or more: the same module constant and value in several modules, or one whose values
    have drifted apart."""
    rows = []
    for name, settings in names.items():
        if not (name.isupper() and len(name) > 3) or name in GATE_FIELDS:
            continue
        by: dict[str, list[str]] = defaultdict(list)
        values: list[object] = []
        for item in settings:
            if item.kind != "module" or item.path.startswith("tests/") or item.value is EXPR \
                    or item.value in (None, True, False, "", 0, (), [], {}):
                continue
            if repr(item.value) not in by:
                values.append(item.value)
            by[repr(item.value)].append(item.where)
        copied = [places for places in by.values() if len(places) > 1]
        if copied:
            rows.append({"name": name, "kind": "copied", "where": [w for places in copied for w in places]})
        if len(by) > 1 and (_overlap(values) or (name.endswith(UNITS) and len(by) <= 4)):
            rows.append({"name": name, "kind": "drifted", "where": [w for ws in by.values() for w in ws]})
    return sorted(rows, key=lambda r: (r["kind"], -len(r["where"]), r["name"]))


def _docstrings(tree: ast.Module) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
            out.add(id(node.body[0].value))
    return out


def _worth(value: object) -> bool:
    """A string that means something on its own: a host, path, URL, address or setting name."""
    return isinstance(value, str) and 4 <= len(value) <= 200 and not any(c.isspace() for c in value) \
        and not (value.startswith(".") and len(value) <= 6) \
        and (bool(SETTING.match(value)) or any(c in value for c in "/:@") or value.count(".") >= 2)


def _setting(name: str) -> str | None:
    """The kind of setting a name holds a number for (``timeout``, ``grace``, ``port``), if it is one."""
    for word in re.split(r"[_\W]+", name.lower()):
        if word in TUNING:
            return word
    return None


def literals(trees: dict[str, ast.Module], names: dict[str, list[Setting]]) -> list[dict]:
    """One setting with no home: the same host, path or setting name written in several modules, or the same
    number given to the same kind of setting (a timeout, a grace, a port) in several modules."""
    where: dict[str, set[str]] = defaultdict(set)
    for path, tree in trees.items():
        if not path.startswith(LITERAL_ROOTS):
            continue
        skip = _docstrings(tree)
        inside_fstring = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)
                          for part in node.values}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and id(node) not in skip and id(node) not in inside_fstring \
                    and _worth(node.value):
                where[repr(node.value)].add(path)
    for name, settings in names.items():
        kind = _setting(name)
        for item in settings if kind else ():
            value = item.value
            if item.path.startswith(LITERAL_ROOTS) and isinstance(value, (int, float)) \
                    and not isinstance(value, bool) and value not in (0, 1, -1):
                where[f"{kind}={value!r}"].add(item.path)
    rows = [{"value": value, "count": len(paths), "where": sorted(paths)}
            for value, paths in where.items() if len(paths) >= LITERAL_MODULES]
    return sorted(rows, key=lambda r: (-r["count"], r["value"]))


def lookup(names: dict[str, list[Setting]], pattern: str) -> list[dict]:
    """Every name matching ``pattern``, with each value it is set to and where, most-set first."""
    found = re.compile(pattern)
    rows = []
    for name, settings in names.items():
        if not found.search(name):
            continue
        values: dict[str, list[str]] = defaultdict(list)
        for item in settings:
            values[repr(item.value) if item.value is not EXPR else EXPR].append(f"{item.where} {item.kind}")
        rows.append({"name": name, "count": len(settings),
                     "values": {value: sorted(places) for value, places in
                                sorted(values.items(), key=lambda kv: -len(kv[1]))}})
    return sorted(rows, key=lambda r: (-r["count"], r["name"]))


def entry_points(root: Path) -> dict:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get("project", {})
    scripts = sorted(project.get("scripts", {}))
    return {"count": len(scripts), "names": scripts}


def delta(root: Path, base: str) -> dict:
    out = subprocess.run(["git", "diff", "--numstat", f"{base}...HEAD"], cwd=root, capture_output=True,
                         text=True, check=True).stdout
    added = removed = 0
    for line in out.splitlines():
        plus, minus, _ = line.split("\t", 2)
        if plus != "-":
            added, removed = added + int(plus), removed + int(minus)
    return {"base": base, "added": added, "removed": removed, "net": added - removed}


def scan(root: Path) -> dict:
    trees = modules(root)
    names = index(trees)
    over, near = sizes(root)
    return {"over": over, "near": near, "names": same_names(trees), "similar": similar(trees),
            "shims": shims(trees, root), "constants": constants(names), "literals": literals(trees, names), "entry_points": entry_points(root)}


def show(report: dict, top: int) -> None:
    def head(title: str, rows: list) -> list:
        print(f"\n## {title} ({len(rows)})")
        return rows[:top]

    for row in head("over the line limit", report["over"]):
        print(f"  {row['lines']:>6}/{row['limit']}  {row['path']}")
    for row in head("near the line limit", report["near"]):
        print(f"  {row['lines']:>6}/{row['limit']}  {row['path']}")
    for row in head("same name in several modules", report["names"]):
        print(f"  {row['count']:>3}  {row['name']}: {', '.join(row['where'][:4])}{' ...' if row['count'] > 4 else ''}")
    for row in head("similar bodies, grouped", report["similar"]):
        print(f"  {row['count']:>3}  ≥{row['score']:.2f}  {', '.join(row['where'][:4])}{' ...' if row['count'] > 4 else ''}")
    for row in head("values hard-coded in several modules", report["literals"]):
        print(f"  {row['count']:>3}  {row['value']}: {', '.join(row['where'][:4])}{' ...' if row['count'] > 4 else ''}")
    for row in head("forwarding shims", report["shims"]):
        print(f"  {row['kind']:<8}  {row['where']}  -> {row['to']}")
    for row in head("constants copied or drifted", report["constants"]):
        print(f"  {row['kind']:<8}  {row['name']}: {', '.join(row['where'][:5])}{' ...' if len(row['where']) > 5 else ''}")
    points = report["entry_points"]
    print(f"\n## console scripts ({points['count']}): {', '.join(points['names'])}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--top", type=int, default=25)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--delta", metavar="BASE")
    parser.add_argument("--name", metavar="REGEX", help="every place a matching name is set, and to what")
    args = parser.parse_args(argv)
    if args.name:
        rows = lookup(index(modules(args.root)), args.name)
        if args.json:
            print(json.dumps(rows, indent=1))
        for row in rows[:args.top] if not args.json else ():
            print(f"{row['count']:>5}  {row['name']}")
            for value, places in list(row["values"].items())[:8]:
                print(f"       {len(places):>4} x {value[:70]}: {', '.join(places[:3])}{' ...' if len(places) > 3 else ''}")
        return 0
    if args.delta:
        result = delta(args.root, args.delta)
        print(json.dumps(result) if args.json else
              f"+{result['added']} -{result['removed']} net {result['net']:+d} since {result['base']}")
        return 0
    report = scan(args.root)
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        show(report, args.top)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
