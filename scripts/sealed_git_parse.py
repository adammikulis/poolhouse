"""Whether the Python files a range of commits changes parse at its tip.

Git objects are read as stored (`sealed_git`).
"""

from __future__ import annotations

import ast
from pathlib import Path

import sealed_git as lg


def unparseable(root: Path, base: str, tip: str) -> list[str]:
    """Python files changed in ``base..tip`` that do not parse at ``tip``; for a ``base`` of no commit here (a new branch), the files of the
    commits no remote-tracking ref holds."""
    names = lg.changed(root, base, tip, "--diff-filter=ACMR") if lg.commit_id(root, base) else lg.unpushed_names(root, tip)
    bad = []
    for name in sorted({n for n in names if n.endswith(".py")}):
        source = lg.blob(root, tip, name)
        if source is None:
            continue
        try:
            ast.parse(source, filename=name)
        except SyntaxError as exc:
            bad.append(f"  {name}:{exc.lineno}: {exc.msg}")
        except ValueError as exc:
            bad.append(f"  {name}: {exc}")
    return bad


