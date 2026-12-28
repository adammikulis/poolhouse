"""The daily check `branches-tidied`: branches and worktrees are cleaned up by themselves, and it is said when they are not.

It reads what the tidy kept of its own failures (`poolhouse.tidy.health`) and then starts one, so a pull request merged
on the web or on another device is tidied within a day with no hook, session or pull having run here. It is `failed`, with
why, when a tidy failed or never finished, or a Poolhouse checkout has no hooks installed (nothing starts a tidy there);
`skipped` when no repository here is known to the tidy.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from poolhouse import backlog_ledger, paths, tidy

__all__ = ["NAME", "check"]

NAME = "branches-tidied"


def _projects() -> list[Path]:
    """The repositories the tidy has been started for, those with a job queue, and the source checkout this runs from."""
    source = paths.source_checkout()
    found = [*tidy.known(), *backlog_ledger.known(), *([source] if source is not None else [])]
    return [path for path in dict.fromkeys(each.resolve() for each in found) if (path / ".git").is_dir()]


def check(*, projects: Callable[[], list[Path]] | None = None, start: Callable[[Path], bool] | None = None) -> tuple[str, str]:
    """``ok``, ``failed`` or ``skipped``, and why: see the module."""
    wrong, looked = [], 0
    for root in (projects or _projects)():
        if not tidy.scoped(root):
            if (root / "scripts" / "install-hooks.py").is_file():
                looked += 1
                wrong.append(f"{root.name}: its git hooks are not installed (python scripts/install-hooks.py), so nothing is tidied")
            continue
        looked += 1
        if why := tidy.health(root):
            wrong.append(f"{root.name}: {why}")
        (start or tidy.start)(root)
    if wrong:
        return "failed", "; ".join(wrong)
    if not looked:
        return "skipped", "no repository with installed hooks is known on this device"
    return "ok", f"no tidy of {looked} repositor{'y' if looked == 1 else 'ies'} failed, and one was started"
