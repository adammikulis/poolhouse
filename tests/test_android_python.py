"""The desktop service also runs on a phone, under CPython for Android, which leaves out some of the standard library."""
from __future__ import annotations

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "poolhouse"
ABSENT = {"grp"}
"""Standard modules CPython for Android does not have."""


def _at_import(body: list[ast.stmt]) -> list[str]:
    """The modules imported by the statements that run when a module is imported: functions are left out, `if` and `try` blocks are not."""
    names: list[str] = []
    for node in body:
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.ClassDef)):
            names += _at_import(node.body + getattr(node, "orelse", []))
    return names


def test_no_module_needs_at_import_what_android_lacks():
    found = [f"{path.relative_to(SOURCE).as_posix()}: {name}" for path in sorted(SOURCE.rglob("*.py"))
             for name in _at_import(ast.parse(path.read_text(encoding="utf-8")).body) if name in ABSENT]
    assert found == []
