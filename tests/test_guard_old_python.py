"""The command guards judge a command under every Python they may run under. A hook whose harness finds an older `python3` first (the
one macOS ships) ran no rule when it failed to load, and a command that crashed the rules ran unjudged. Every command here is only
judged, never run."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "scripts" / "hooks"
SYSTEM = Path("/usr/bin/python3")
PYTHONS = [sys.executable, *([str(SYSTEM)] if SYSTEM.exists() else [])]
"""This Python and, where there is one, the system's own, which may be older."""
LONG = "a" * 300
"""A name longer than any file system takes."""


@pytest.fixture
def tree(tmp_path) -> Path:
    (tmp_path / "home").mkdir()
    (tmp_path / "work" / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / "work" / "scripts" / "hooks").mkdir(parents=True)
    (tmp_path / "work" / "scripts" / "hooks" / "primary-only").write_text("", encoding="utf-8")
    return tmp_path / "work"


def ask(command: str, tree: Path, python: str, hook: str = "claude-bash-guard", tool: str = "Bash") -> subprocess.CompletedProcess:
    sent = {"tool_name": tool, "cwd": str(tree), "tool_input": {"command": command}}
    env = {**os.environ, "HOME": str(tree.parent / "home"), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([python, str(HOOKS / hook)], input=json.dumps(sent), text=True, capture_output=True, env=env, timeout=90)


ORDINARY = ["ls", "git status", "python3 -c 'x = a[t-3]'", "ls '[z-a]'", "find . -name '[z-a]' -delete", "cp a['z-a'] b",
            "ls a**b", "cp x " + LONG, "mv x " + LONG]


@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("command", ORDINARY, ids=range(len(ORDINARY)))
def test_an_ordinary_command_is_judged_and_runs(command, python, tree) -> None:
    done = ask(command, tree, python)
    assert done.returncode == 0, (python, command[:60], done.stderr[-600:])


REFUSED = ["git push origin main", "git stash", "ls a**b; echo x > .git/config", "ls '[z-a]'; chmod -x .git/hooks/pre-push",
           "cp x " + LONG + "; git add -A"]


@pytest.mark.redteam
@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("command", REFUSED, ids=range(len(REFUSED)))
def test_a_refused_command_stays_refused_whatever_else_it_holds(command, python, tree) -> None:
    done = ask(command, tree, python)
    assert done.returncode == 2, (python, command[:60], done.returncode, done.stderr[-600:])


@pytest.mark.parametrize("python", PYTHONS)
def test_a_command_given_to_another_tool_is_judged(python, tree) -> None:
    done = ask("ls '[z-a]'", tree, python, hook="claude-tool-guard", tool="mcp__shell__run")
    assert done.returncode == 0, (python, done.stderr[-600:])


GUARD_FILES = [*(HOOKS / name for name in ("claude-bash-guard", "claude-edit-guard", "claude-tool-guard", "rules_loader.py",
                                           "subagent_records.py", "guard_index.py")),
               *(ROOT / "src" / "poolhouse" / name for name in ("worktreerules.py", "protectedwrites.py"))]
"""The files the command guards load by path, before any version of Python is checked."""


def _joins_types(source: str) -> bool:
    """Whether an annotation of ``source`` joins types with `|`, which a Python before 3.10 evaluates and fails on."""
    for node in ast.walk(ast.parse(source)):
        notes = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            notes = [a.annotation for a in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg) if a]
            notes.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            notes = [node.annotation]
        if any(isinstance(part, ast.BinOp) and isinstance(part.op, ast.BitOr) for note in notes if note for part in ast.walk(note)):
            return True
    return False


@pytest.mark.parametrize("path", GUARD_FILES, ids=[p.name for p in GUARD_FILES])
def test_a_guard_file_leaves_its_joined_annotations_unevaluated(path) -> None:
    source = path.read_text(encoding="utf-8")
    assert "from __future__ import annotations" in source or not _joins_types(source)
