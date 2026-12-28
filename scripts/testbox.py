"""A bare ``pytest`` or ``python -m pytest`` in a coding box is the same fenced run as ``poolhouse test``.

A box cannot nest a sandbox, bind a port or reach a test node, so a test run there is made by the launcher outside it
(`poolhouse.isolation.test_run`), which runs ``poolhouse test`` and nothing else. `tests/conftest.py` calls `hand_over` as pytest starts: in a box it
replaces that process with the client that asks the launcher for the ``poolhouse test`` line of the same selection, which prints what the run
printed and exits with its status. A run that names nothing of this checkout, and one that runs no test (``--help``), stays where it is.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

__all__ = ["ENV", "command", "hand_over"]

ENV = "POOLHOUSE_TESTS"
"""In a coding box, the client's command line as JSON, to which a test command is appended (`isolation.environment`)."""
STAYS = frozenset(("-h", "--help", "-V", "--version", "--fixtures", "--funcargs", "--fixtures-per-test", "--markers"))
"""Options under which pytest runs no test."""
TAKES = frozenset(("-k", "-m", "-p", "-c", "-o", "-W", "-r", "--rootdir", "--confcutdir", "--deselect", "--ignore", "--ignore-glob", "--junitxml",
                   "--junit-xml", "--maxfail", "--durations", "--durations-min", "--tb", "--log-level", "--log-cli-level", "--log-file",
                   "--override-ini", "--basetemp", "--color", "--capture", "--import-mode", "--dist", "--timeout-method"))
"""Options of pytest whose value may be the next word, which is then no test file."""


def command(arguments: Sequence[str], folder: Path, root: Path) -> list[str] | None:
    """The ``poolhouse test`` line that runs what ``pytest ARGUMENTS`` in ``folder`` would, over the checkout ``root``: its test files named from
    the root, the slow ones only where ``--slow`` is given (``all``), else as pytest alone leaves them out (``full``). None where the run is
    not of this checkout or runs no test."""
    root, folder = root.resolve(), folder.resolve()
    words = list(arguments)
    files: list[str] = []
    options: list[str] = []
    slow = False
    at = 0
    while at < len(words):
        word = words[at]
        name, equals, value = word.partition("=")
        following = words[at + 1] if at + 1 < len(words) else ""
        if name in STAYS:
            return None
        if word == "--slow":
            slow = True
        elif name in ("-n", "--numprocesses") or (word.startswith("-n") and not word.startswith("--")):
            if name in ("-n", "--numprocesses") and not equals:
                value, at = following, at + 1
            else:
                value = value or word[2:]
            if value.isdigit():   # `auto` and `logical` are the broker's to say, as for a run of `poolhouse test` that names none
                options += ["-n", value]
        elif name == "--timeout":   # `poolhouse test` has a `--timeout` of its own, for waiting on a job
            if not equals:
                value, at = following, at + 1
            options += ["-o", f"timeout={value}"]
        elif word.startswith("-"):
            options.append("--collect-only" if word == "--co" else word)   # `--co` would be read as the start of `--confine`
            if word in TAKES and at + 1 < len(words):
                options.append(following)
                at += 1
        else:
            file, mark, test = word.partition("::")
            path = (folder / file).resolve()
            if not path.exists():
                files.append(word)   # pytest says that it does not exist
            elif not path.is_relative_to(root):
                return None
            elif path != root:
                files.append(path.relative_to(root).as_posix() + mark + test)
        at += 1
    if not any(not each.startswith("-") for each in words) and folder != root:
        if not folder.is_relative_to(root):
            return None
        files.append(folder.relative_to(root).as_posix())
    return ["poolhouse", "test", "all" if slow else "full", *files, *options]


def hand_over(config: object, root: Path) -> None:
    """In a coding box, replace this pytest with the client that has the launcher run the same selection (`command`); elsewhere do nothing."""
    named = os.environ.get(ENV)
    if not named or hasattr(config, "workerinput"):
        return
    asked = config.invocation_params
    line = command(asked.args, Path(asked.dir), root)
    if line is None:
        return
    capture = config.pluginmanager.getplugin("capturemanager")
    if capture is not None:
        capture.stop_global_capturing()   # else what the client prints goes to pytest's capture file, which nothing reads after this
    client = json.loads(named)
    print(f"test: in a coding box this pytest is run outside it as: {' '.join(line)}", file=sys.stderr, flush=True)
    sys.stdout.flush()
    os.execv(client[0], [*client, *line])  # noqa: S606 - the launcher wrote the command; there is no shell to name
