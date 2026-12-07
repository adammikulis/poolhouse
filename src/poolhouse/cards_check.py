"""What the card runner settles for itself once a card's agent has ended: that its commit changes only what the card allows (`outside`), and
that the card's check passes on that commit, run again by this process (`rerun`). Nothing the agent's record says counts for either.

The check runs as the agent's shell does, as this account with no sandbox, in a checkout of the commit in a folder of its own, and what it leaves
running is ended with it: the processes it started and no other. The runner of the check is the base commit's: a commit that changes it, or anything
else that judges a card (`cards.guarded`), is outside what any card allows and is never run.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from poolhouse import (
    agent_task_candidate,
    agent_task_passes,
    agent_task_record,
    cards,
    platform,
)
from poolhouse.errors import Denied
from poolhouse.isolation.environment import SHELL, SHELL_DEFAULT_S
from poolhouse.process_work import Silence
from poolhouse.serve.process import kill_process_tree

__all__ = ["outside", "rerun"]

SAID = 300
"""The characters of a failed check's own last words that are repeated."""
FAILED = (Denied, OSError, RuntimeError, ValueError)


def _text(root: Path, commit: str, path: str) -> str:
    return agent_task_candidate.git(root, "show", f"{commit}:{path}").decode("utf-8")


def _held(root: Path, base: str) -> dict[str, cards.Card]:
    """The cards the commit ``base`` holds, by id."""
    names = agent_task_candidate.git(root, "ls-tree", "-z", "--name-only", base, f"{cards.FOLDER}/").split(b"\0")
    paths = [os.fsdecode(name) for name in names if name.endswith(b".toml")]
    return {Path(path).stem: cards.card_from(Path(path).stem, _text(root, base, path)) for path in paths}


def _lands(root: Path, card: cards.Card, change: tuple[str, str], commits: tuple[str, str]) -> bool:
    """Whether ``change`` (git's status letter and the path) between ``commits`` (base, work) is one of the edits that land ``card``: its own file
    deleted, its id taken out of the `after` of a card that waited for it, or, when it closes a row no other card names, that row deleted."""
    (status, path), (base, commit) = change, commits
    if path == f"{cards.FOLDER}/{card.id}.toml":
        return status == "D"
    if status != "M":
        return False
    if path.startswith(f"{cards.FOLDER}/") and path.endswith(".toml"):
        old = _held(root, base).get(Path(path).stem)
        if old is None or path != f"{cards.FOLDER}/{old.id}.toml" or card.id not in old.after:
            return False
        wanted = dataclasses.replace(old, after=tuple(each for each in old.after if each != card.id))
        return cards.card_from(old.id, _text(root, commit, path)) == wanted
    if path != cards.BACKLOG or not card.closes or any(each.row == card.row for ident, each in _held(root, base).items() if ident != card.id):
        return False
    before, after = _text(root, base, path).splitlines(), _text(root, commit, path).splitlines()
    return any(any(cell.startswith(card.row) for cell in cards.cells(line)) and before[:at] + before[at + 1:] == after
               for at, line in enumerate(before))


def outside(root: Path, card: cards.Card, base: str, commit: str) -> str:
    """Why the work ``commit``, made on ``base``, is not the card's to hand over: it is no single commit on that base, or it changes a path that is
    neither one the card writes or creates nor an edit that lands it. Empty when it is."""
    try:
        if agent_task_candidate.git(root, "rev-list", "--parents", "-n", "1", commit).decode().split()[1:] != [base]:
            return "its work is not one commit on the commit it started from"
        words = agent_task_candidate.git(root, "diff-tree", "-r", "-z", "--no-renames", "--name-status", base, commit).split(b"\0")
        allowed = {*card.write, *(each for each in card.creates if "::" not in each)}
        extra = []
        for status, name in zip(words[::2], words[1::2], strict=False):
            path = os.fsdecode(name)
            if path in allowed and not cards.guarded(path):
                continue
            if not _lands(root, card, (status.decode(), path), (base, commit)):
                extra.append(path)
    except FAILED as why:
        return f"what it changed could not be read: {why}"
    return f"it changed what its card does not allow: {agent_task_record.cleaned(', '.join(extra), SAID)}" if extra else ""


def _end(process: subprocess.Popen[bytes]) -> None:
    """End what ``process`` started and nothing else: its tree while it runs, then what is left of its own process group."""
    if process.poll() is None:
        kill_process_tree(process.pid, grace_s=2)
    if not platform.is_windows():
        with contextlib.suppress(ProcessLookupError, PermissionError):
            platform.terminate_process_group(process, force=True)
    process.wait()


def _run(tree: Path, check: str, name: str, log: Path, quiet: float) -> str:
    """Why ``check`` does not pass in the folder ``tree``, run as the shell of agent ``name`` runs a command and ended only when for ``quiet``
    seconds it has printed nothing and used no processor time."""
    shell = (shutil.which("bash") or "bash") if platform.is_windows() else SHELL
    with log.open("wb") as out:
        process = platform.start_process([shell, "-c", check], cwd=tree, env={**agent_task_passes.shell_environment(name), "PWD": str(tree)},
                                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        try:
            silence, size = Silence(process.pid, quiet), 0
            while (status := process.poll()) is None:   # as an agent's shell command: no length of time ends it while it prints or works
                if (now := log.stat().st_size) != size:
                    size = now
                    silence.heard()
                if silence.over():
                    return f"its check was silent for {silence.limit:.0f}s (it printed nothing and used no processor time) on the committed tree"
                time.sleep(.1)
        finally:
            _end(process)
    if not status:
        return ""
    lines = [line.strip() for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    said = agent_task_record.cleaned(" | ".join(lines[-3:])[-SAID:], SAID)
    return f"its check does not pass on the committed tree (exit {status}): {said}"


def rerun(root: Path, card: cards.Card, commit: str, name: str, log: Path) -> str:
    """Why ``card``'s check does not pass on ``commit``, the work of agent ``name``: it is checked out in a folder of its own and the check is
    run there by this process, with what it prints kept in ``log``. Empty when it exits 0."""
    try:
        with tempfile.TemporaryDirectory(prefix="poolhouse-card-check-") as held:
            tree = Path(os.path.realpath(held)) / "tree"
            agent_task_candidate.git(root, "worktree", "add", "--quiet", "--detach", str(tree), commit)
            try:
                return _run(tree, card.check, name, log, SHELL_DEFAULT_S)
            finally:
                with contextlib.suppress(OSError, ValueError):
                    agent_task_candidate.git(root, "worktree", "remove", "--force", str(tree))
    except FAILED as why:
        return f"its check could not be rerun: {agent_task_record.cleaned(why, SAID)}"
