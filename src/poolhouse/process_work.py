"""Whether a program that writes nothing is still at work: the processor time of a process and of every program below it, and the programs that start
and end under it.

``Tree`` answers it for one look to the next; ``Silence`` is the rule of a command with no length of its own, which is ended only when for a time it
has written no byte and its tree has not worked (`agent_task_shell`, `cards_check`).
"""

from __future__ import annotations

import time

import psutil

__all__ = ["BUSY", "LOOK_S", "Silence", "Tree"]

LOOK_S = 0.25
"""Seconds between two looks at the processes of a command: a look walks the system's process table (about 8 ms on a Mac), and a program that starts and
ends a short program in a fraction of a second is seen as often as it is in the tree."""
BUSY = 0.05
"""Processor seconds, per second between two looks, that count as work: five percent of one core, which a program that only waits does not use. A
command that waits on a disk or a network below that for its whole limit (a clone, a big copy) is ended as one that makes no progress."""


class Tree:
    """The process ``pid`` and every program below it, looked at from one call of `moved` to the next.

    The processor time each process used is kept as the most it was seen to have used: a program that ends takes its time out of the tree (the
    time of the programs it started is the parent's own only where the system keeps it, which macOS and Windows do not), so a total would fall
    whenever one ended. A process not seen before (one that started since the last look) is work in itself: a loop that starts short programs
    uses most of its time in processes that are gone before they are looked at.
    """

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._seen: dict[tuple[int, float], float] = {}
        self._at = time.monotonic()
        self._look()

    def _look(self) -> tuple[bool, float]:
        """The processes now: whether one is new since the last look, and the processor seconds the others gained."""
        new, gained = False, 0.0
        try:
            root = psutil.Process(self.pid)
            tree = [root, *root.children(recursive=True)]
        except (OSError, psutil.Error):
            return False, 0.0
        for each in tree:
            try:
                key, used = (each.pid, each.create_time()), sum(each.cpu_times()[:4])
            except (OSError, psutil.Error):   # one that ended while the others are walked
                continue
            if key not in self._seen:
                new = True
            else:
                gained += max(0.0, used - self._seen[key])
            self._seen[key] = max(used, self._seen.get(key, 0.0))
        return new, gained

    def moved(self, busy: float = BUSY) -> bool:
        """Whether since the last look a process started or the tree used more than ``busy`` processor seconds for each second between the looks."""
        before, self._at = self._at, time.monotonic()
        new, gained = self._look()
        return new or gained > busy * (self._at - before)


class Silence:
    """A command ended only when for ``limit`` seconds it has written nothing and its tree has not worked."""

    def __init__(self, pid: int, limit: float) -> None:
        self.limit, self.began = limit, time.monotonic()
        self.active, self._looked = self.began, self.began
        self.printed: float | None = None
        """Seconds into the run of its last output; None while it has written none."""
        self._tree = Tree(pid)

    def heard(self) -> None:
        """The command wrote."""
        self.active = time.monotonic()
        self.printed = self.active - self.began

    def quiet(self) -> float:
        """Seconds since the command last wrote or worked; its tree is looked at every `LOOK_S`."""
        now = time.monotonic()
        if now - self._looked >= LOOK_S:
            self._looked = now
            if self._tree.moved():
                self.active = now
        return now - self.active

    def over(self) -> bool:
        """Whether it has been quiet for its limit."""
        return self.quiet() >= self.limit
