"""How much processor time a process and the programs it started have used: the sign that a program which writes nothing is still at work."""

from __future__ import annotations

import psutil

__all__ = ["worked"]


def worked(pid: int) -> float:
    """The processor seconds (user and system, its own and those of the programs it started that ended) the process ``pid`` and every program
    below it have used; 0 where that cannot be asked."""
    try:
        tree = psutil.Process(pid)
        return sum(sum(each.cpu_times()[:4]) for each in (tree, *tree.children(recursive=True)))
    except (OSError, psutil.Error):
        return 0.0
