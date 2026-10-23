"""How much of the suite an agent may run locally: the files it changed, any number of them, never the whole suite."""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

import testargs
import testcommand
import testoptions

WHOLE_TIERS = ("fast", "full", "slow", "all")
AGENT_MARKERS = ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE", "CODEX_THREAD_ID", "CODEX_SESSION_ID")
REFUSAL = "the whole suite runs on a schedule and on pull requests; name the test files your change affects (scripts/test all <files>)"


class Refused(ValueError):
    """A run an agent may not ask the broker for."""


def agent_marked(env: Mapping[str, str] | None = None) -> bool:
    """Whether ``env`` (the process's by default) marks an agent or a harness process; a person's terminal sets none."""
    env = os.environ if env is None else env
    return any(env.get(name) for name in AGENT_MARKERS)


def _files(paths: list[str], root: Path) -> set[str]:
    found: set[str] = set()
    for word in paths:
        path = root / word.split("::", 1)[0]
        if path.is_file():
            found.add(str(path.resolve()))
        elif path.is_dir():
            found.update(str(item.resolve()) for item in path.rglob("test_*.py"))
    return found


def named_files(words: list[str], root: Path) -> set[str]:
    """Explicitly selected files; nodes count as their file and directories include their tests."""
    return _files(testoptions.explicit(words), root)


def prerequisite_files(words: list[str], root: Path) -> list[str] | None:
    """Files selected by pytest, including defaults, for conservative prerequisite planning."""
    found = _files(testoptions.positional(words), root)
    return sorted(Path(path).relative_to(root.resolve()).as_posix() for path in found) or None


def command_prerequisites(commands: list[list[str]], root: Path, workers: int) -> list[str] | None:
    """The union of every pytest step's prerequisite files, or conservative default selection."""
    found = set()
    for command in commands:
        if 'pytest' not in command:
            continue
        shown = testcommand.with_workers(command, workers)
        files = prerequisite_files(shown[shown.index('pytest') + 1:], root)
        if files is None:
            return None
        found.update(files)
    return sorted(found) or None


def selects_whole_suite(words: list[str], root: Path) -> bool:
    """Whether the files the words name include every test file under ``root/tests``."""
    suite = {str(item.resolve()) for item in (root / "tests").rglob("test_*.py")}
    return bool(suite) and suite <= named_files(words, root)


def tier_refusal(tier: str, words: list[str], root: Path, env: Mapping[str, str] | None = None) -> str:
    """The refusal line for an agent's run of ``tier``: a whole-suite tier needs named files, and no tier may name every test file."""
    if not agent_marked(env):
        return ""
    return REFUSAL if (tier in WHOLE_TIERS and not named_files(words, root)) or selects_whole_suite(words, root) else ""


def runner_refusal(argv: list[str], root: Path, env: Mapping[str, str] | None = None) -> str:
    """Validate a runner job's scope after its own options have been parsed."""
    if not argv or not agent_marked(env):
        return ''
    words = testargs.pytest_arguments(argv) if argv[0] in testargs.FOREGROUND else argv[1:]
    return tier_refusal(argv[0], words, root, env)


def size_refusal(words: list[str], root: Path, env: Mapping[str, str] | None = None) -> str:
    """The refusal line for an agent's pytest run that names every test file, or an empty string."""
    if not agent_marked(env):
        return ""
    return REFUSAL if selects_whole_suite(words, root) else ""
