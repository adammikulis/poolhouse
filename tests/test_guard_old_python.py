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


READER_FILES = [*(HOOKS / name for name in ("claude-hook-failures", "claude-session-end", "hook_failures.py", "hook_state.py",
                                            "workspace_hook.py")),
                *(ROOT / "src" / "poolhouse" / name for name in ("__init__.py", "api/__init__.py", "errors.py", "macauth.py",
                                                                 "redact/__init__.py", "redact/secrets.py"))]
"""What the hooks that tell and record hook failures load, with the credential patterns they take from the package."""
GUARD_FILES += READER_FILES

LOAD_READER = """
import importlib, importlib.machinery, importlib.util, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
for number, path in enumerate(sys.argv[3:]):
    loader = importlib.machinery.SourceFileLoader("_reader_file_%d" % number, path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.modules[loader.name] = module
    loader.exec_module(module)
importlib.import_module("poolhouse.redact.secrets")
"""
"""Loads each hook file named, then the package's patterns as the reader imports them; no `main` runs."""


@pytest.mark.parametrize("python", PYTHONS)
def test_what_tells_a_hook_failure_loads(python, tree) -> None:
    env = {**os.environ, "HOME": str(tree.parent / "home")}
    hooks = [str(path) for path in READER_FILES if path.parent == HOOKS]
    done = subprocess.run([python, "-I", "-B", "-c", LOAD_READER, str(HOOKS), str(ROOT / "src"), *hooks], env=env, cwd=tree,
                          text=True, capture_output=True, timeout=90)
    assert done.returncode == 0, (python, done.stderr[-1200:])


POSSESSIVE = ("(?>", "++", "*+", "?+", "}+")
"""How a pattern says that a repetition or a group gives nothing back, which `re` reads from Python 3.11."""


def _newer_in_the_reader(source: str) -> list[str]:
    """What ``source`` holds that Python 3.9 cannot take: a name or a call it lacks, or a repetition `re` cannot read."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "datetime" and "UTC" in {name.name for name in node.names}:
            found.append(f"datetime.UTC, line {node.lineno}")
        elif isinstance(node, ast.Call):
            found += [f"{word.arg}=, line {node.lineno}" for word in node.keywords if word.arg in ("slots", "kw_only", "strict")]
            if getattr(node.func, "attr", "") == "compile" and node.args:
                found += [f"possessive repetition, line {part.lineno}" for part in ast.walk(node.args[0])
                          if isinstance(part, ast.Constant) and isinstance(part.value, str)
                          and any(mark in part.value for mark in POSSESSIVE)]
    return found


def test_what_tells_a_hook_failure_holds_nothing_python_3_9_cannot_take() -> None:
    found = {str(path.relative_to(ROOT)): newer for path in READER_FILES
             if (newer := _newer_in_the_reader(path.read_text(encoding="utf-8")))}
    assert not found


@pytest.mark.parametrize("path", GUARD_FILES, ids=[p.name for p in GUARD_FILES])
def test_a_guard_file_leaves_its_joined_annotations_unevaluated(path) -> None:
    source = path.read_text(encoding="utf-8")
    assert "from __future__ import annotations" in source or not _joins_types(source)
