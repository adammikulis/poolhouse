"""Whether a program that writes nothing is still at work: the processor time of a process and of every program below it, and the programs that start
and end under it.

``Tree`` answers it for one look to the next; ``Silence`` is the rule of a command with no length of its own, which is ended only when for a time it
has written no byte and its tree has not worked (an agent's shell, a check).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import psutil

__all__ = ["BUSY", "LOOK_S", "Silence", "Tree"]

LOOK_S = 0.25
"""Seconds between two looks at the processes of a command: a look walks the system's process table (about 8 ms on a Mac), and a program that starts and
ends a short program in a fraction of a second is seen as often as it is in the tree."""
FIRST_SEEN_S = 0.005
"""Processor seconds a process that is new since the last look must already have used to count as work. A program that only waits (`sleep`, which
a loop that polls starts every second) uses about two milliseconds in starting; one that does something (an interpreter) uses ten or more."""
BUSY = 0.05
"""Processor seconds, per second between two looks, that count as work: five percent of one core, which a program that only waits does not use. A
command that waits on a disk or a network below that for its whole limit (a clone, a big copy) is ended as one that makes no progress."""


def _used(each: psutil.Process) -> float:
    """The processor seconds ``each`` and the programs it waited for have used. Linux counts a process's own in clock ticks of ten milliseconds, sampled,
    so a program that took eight milliseconds to start has used none or ten; its scheduler says to the nanosecond, and that is read where it is there."""
    times = each.cpu_times()
    own = times[0] + times[1]
    if sys.platform.startswith("linux"):
        try:
            tasks = Path(f"/proc/{each.pid}/task")
            own = max(own, sum(int((task / "schedstat").read_text().split()[0]) for task in tasks.iterdir()) / 1e9)
        except (OSError, ValueError, IndexError):   # a thread that ended while they were read, or no scheduler statistics in this kernel
            pass
    return own + times[2] + times[3]


class Tree:
    """The process ``pid`` and every program below it, looked at from one call of `moved` to the next.

    The processor time each process used is kept as the most it was seen to have used: a program that ends takes its time out of the tree (the
    time of the programs it started is the parent's own only where the system keeps it, which macOS and Windows do not), so a total would fall
    whenever one ended. A process not seen before (one that started since the last look) is work if it has used `FIRST_SEEN_S` of processor time
    already, and never for appearing alone: a loop that starts short programs that compute uses most of its time in processes that are gone before
    they are looked at, and a loop that only starts `sleep` is not at work. What is kept is the processes of the last look only.
    """

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._seen: dict[tuple[int, float], float] = {}
        self._at = time.monotonic()
        self._look()

    def _look(self) -> tuple[bool, float]:
        """The processes now: whether one is new since the last look, and the processor seconds the others gained."""
        new, gained, alive = False, 0.0, set()
        try:
            root = psutil.Process(self.pid)
            tree = [root, *root.children(recursive=True)]
        except (OSError, psutil.Error):
            return False, 0.0
        for each in tree:
            alive.add(each.pid)
            try:
                key, used = (each.pid, each.create_time()), _used(each)
            except (OSError, psutil.Error):   # one that ended while the others are walked
                continue
            if key not in self._seen:
                new = new or used >= FIRST_SEEN_S
            else:
                gained += max(0.0, used - self._seen[key])
            self._seen[key] = max(used, self._seen.get(key, 0.0))
        self._seen = {key: used for key, used in self._seen.items() if key[0] in alive}
        return new, gained

    def __len__(self) -> int:
        """The processes remembered: those of the last look."""
        return len(self._seen)

    def moved(self, busy: float = BUSY) -> bool:
        """Whether since the last look a process that had worked began or the tree used more than ``busy`` processor seconds for each second between the looks."""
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
