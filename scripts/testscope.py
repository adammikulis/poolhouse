"""How much of the suite an agent may run locally: the files it changed, any number of them, never the whole suite, which runs only for a release."""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

WHOLE_TIERS = ("fast", "full", "slow", "all")
TIERS = ("quick", "gate", *WHOLE_TIERS)
AGENT_MARKERS = ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE", "CODEX_THREAD_ID", "CODEX_SESSION_ID")
REFUSAL = "the whole suite runs only for a release, on GitHub; name the test files your change affects (poolhouse test all <files>)"


class Refused(ValueError):
    """A run an agent may not ask the broker for."""


def agent_marked(env: Mapping[str, str] | None = None) -> bool:
    """Whether ``env`` (the process's by default) marks an agent or a harness process; a person's terminal sets none."""
    env = os.environ if env is None else env
    return any(env.get(name) for name in AGENT_MARKERS)


def named_files(words: list[str], root: Path) -> set[str] | None:
    """The test files the pytest words name: a file or node id counts as its file, a directory as every test file under it.

    Which words are paths is pytest's parser's to say, so no option and no option's value is a name, nor is a file that holds no tests.
    None when the parser cannot read the words."""
    import testoptions

    paths = testoptions.known_positional(words)
    if paths is None:
        return None
    found: set[str] = set()
    for word in paths:
        path = root / word.split("::", 1)[0]
        if path.is_file() and (path.match("test_*.py") or path.match("*_test.py")):
            found.add(str(path.resolve()))
        elif path.is_dir():
            found.update(str(item.resolve()) for item in path.rglob("test_*.py"))
    return found


def selects_whole_suite(words: list[str], root: Path) -> bool:
    """Whether the files the words name include every test file under ``root/tests``; words that cannot be read may, so they do."""
    suite = {str(item.resolve()) for item in (root / "tests").rglob("test_*.py")}
    named = named_files(words, root)
    return bool(suite) and (named is None or suite <= named)


def tier_refusal(argv: list[str], root: Path, env: Mapping[str, str] | None = None) -> str:
    """The refusal line for an agent's test run ``argv``: a whole-suite tier needs named files, and no tier may name every test file.

    The tier is the first tier name among the words, wherever the runner's own options put it."""
    if not agent_marked(env):
        return ""
    tier = next((word for word in argv if word in TIERS), "")
    return REFUSAL if (tier in WHOLE_TIERS and not named_files(argv, root)) or selects_whole_suite(argv, root) else ""


def size_refusal(words: list[str], root: Path, env: Mapping[str, str] | None = None) -> str:
    """The refusal line for an agent's pytest run that names every test file, or an empty string."""
    if not agent_marked(env):
        return ""
    return REFUSAL if selects_whole_suite(words, root) else ""
