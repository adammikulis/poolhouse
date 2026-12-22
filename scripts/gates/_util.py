"""Shared parsing for the checkers: which files to read, and how to name a call."""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "venv",
}

_NODE = "app/poolhouse-node/src/"
GENERATED_RUST = frozenset(
    [f"{_NODE}contract{part}.rs" for part in
     ("", "_authority_admission", "_launch_data", "_lifecycle", "_native_message", "_native_selection", "_operations", "_transcripts")]
    + ["app/src-tauri/src/generated/passive_service.rs"])
"""What `scripts/generate_node_contract.py` writes in Rust under `app`, beside its `contract_types` folder."""


def generated(where: str, text: str) -> bool:
    """True when the repo-relative path is one the generator writes and the file opens with its marker."""
    written = where in GENERATED_RUST or where.startswith(f"{_NODE}contract_types/")
    return written and text.startswith("// Generated ")


@cache
def python_files(root: Path, roots: tuple[str, ...]) -> tuple[Path, ...]:
    """Every .py file under the given repo-relative directories."""
    out: list[Path] = []
    for name in roots:
        base = root / name
        if not base.exists():
            continue
        if base.is_file():
            out.append(base)
            continue
        for path in base.rglob("*.py"):
            if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in path.parts):
                continue
            out.append(path)
    return tuple(sorted(out))


def rel(path: Path, root: Path) -> str:
    """The path as written relative to the repo root, with forward slashes."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


@cache
def read(path: Path) -> str:
    """The file's text, empty if it cannot be decoded."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


@cache
def parse(path: Path) -> ast.Module | None:
    """The file's syntax tree, or None if it does not parse."""
    source = read(path)
    if not source:
        return None
    try:
        return ast.parse(source, filename=str(path))
    except SyntaxError:
        return None


def exempt(relpath: str, prefixes: tuple[str, ...]) -> bool:
    """True when the path is one of the owners, or inside one."""
    return any(relpath == p or relpath.startswith(p.rstrip("/") + "/") for p in prefixes)


def dotted(node: ast.expr) -> str:
    """The dotted source text of a Name/Attribute expression, empty otherwise."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    parts.append(node.id)
    return ".".join(reversed(parts))


def import_map(tree: ast.Module) -> dict[str, str]:
    """Local name -> the module path it was imported from."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    bound[head] = head
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def qualify(name: str, bound: dict[str, str]) -> str:
    """The dotted name with its first segment expanded through the imports."""
    if not name:
        return ""
    head, _, rest = name.partition(".")
    target = bound.get(head)
    if target is None:
        return name
    return f"{target}.{rest}" if rest else target


@cache
def calls(tree: ast.Module) -> tuple[tuple[ast.Call, str], ...]:
    """Every call in the tree with its qualified dotted name."""
    bound = import_map(tree)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            out.append((node, qualify(dotted(node.func), bound)))
    return tuple(out)


DEFAULT_INPUTS = ("src", "tests", "scripts", "pyproject.toml")
"""What a checker of python code reads: the code, the tests and the project's own settings."""
EVERYTHING = "."
"""An input naming every file the repository does not ignore, tracked or not."""


def _held(root: Path, inputs: tuple[str, ...]) -> list[Path]:
    """The files under the named inputs; every unignored file when an input is ``EVERYTHING``."""
    if EVERYTHING in inputs:
        listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=root,
                                capture_output=True, check=False)
        if listed.returncode == 0:
            return sorted(root / n for n in listed.stdout.decode().split("\0") if n and (root / n).is_file())
        return sorted(p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)
    held: list[Path] = []
    for base in inputs:
        place = root / base
        held += [place] if place.is_file() else sorted(place.rglob("*")) if place.is_dir() else []
    return held


def tree_fingerprint(root: Path, inputs: tuple[str, ...] = DEFAULT_INPUTS) -> str:
    """A hash of every file under ``inputs`` (repo-relative files and directories) and of the interpreter."""
    digest = hashlib.sha256(f"{sys.version}\0{sys.executable}".encode())
    for path in _held(root, inputs):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def remembered(root: Path, name: str, compute, salt: str = "", fingerprint: str = ""):
    """``compute()`` as JSON, kept in the temporary directory under the tree's fingerprint.

    A tree byte-identical to one already computed gets the stored answer back; ``salt`` is
    whatever else the answer depends on and ``fingerprint`` the tree's hash when the caller
    already has it.
    """
    key = hashlib.sha256(f"{fingerprint or tree_fingerprint(root)}\0{salt}".encode()).hexdigest()
    kept = Path(tempfile.gettempdir()) / "poolhouse-gates" / f"{name}-{key}.json"
    try:
        return json.loads(kept.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    value = compute()
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps(value), encoding="utf-8")
    return value
