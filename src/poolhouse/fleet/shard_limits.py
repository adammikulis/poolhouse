"""What a received test run may spend besides time: processes, memory and scratch disk, watched while it runs.

A Windows executor is held by a Job object the node sets up with a process count and a memory cap (`shard/proc.rs`), so only the scratch disk is
watched here. On POSIX there is no per-run limit the system keeps for us: `RLIMIT_NPROC` counts every process of the user, not the run's, and
macOS keeps no `RLIMIT_AS` or `RLIMIT_DATA` at all, so the run's own process tree (the process it leads and everything below it) is read once a second (psutil) and the run is ended when it is over a
cap. A burst between two readings is not caught, and a process that left the tree (a parent that ended, `setsid`) is not counted: this is a watch, not a wall.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import psutil

__all__ = ["LIMITED", "MOST_FILES", "MOST_PROCESSES", "POLL_S", "Caps", "Watch", "caps_for", "measure", "tree_bytes"]

LIMITED = 125
"""The exit status of a run that was ended for going over a cap (124 is the time limit, 130 a cancellation)."""
POLL_S = 1.0
"""How often a run's group and scratch folder are read: a runaway fills a disk or a process table in more than a second only when it is slow."""
MOST_FILES = 1_000_000
"""The files a run may leave in its scratch folder: a tree of at most 24 MiB packed is a few thousand files and a build a few hundred thousand; more is a runaway
(and each one costs an inode, which a disk has a fixed number of)."""
MOST_PROCESSES = 1024
"""The processes a run may have at once, the same number as the node's Job on Windows (`MOST_PROCESSES` in `shard/proc.rs`). This repository's runner with
a worker for every core of a large machine starts a few hundred; macOS refuses a user more than 2,666 (`kern.maxprocperuid`). More than this is a fork loop."""


@dataclass(frozen=True)
class Caps:
    """The most a run may spend; 0 turns a cap off."""

    processes: int = 0
    memory: int = 0
    disk: int = 0


def physical_memory() -> int:
    """The bytes of memory this device has; 0 when it cannot be read."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        return 0


def caps_for(scratch: Path) -> Caps:
    """The caps of a run on this device: half its memory (the device is no run's to take whole) and half the free space of the disk the scratch
    folder is on (what the run and the device's other users share), and `MOST_PROCESSES`."""
    free = shutil.disk_usage(scratch).free
    return Caps(processes=MOST_PROCESSES, memory=physical_memory() // 2, disk=free // 2)


def measure(folder: Path, most_files: int, stop: threading.Event | None = None, progress=None) -> tuple[int, int]:
    """The bytes the files under ``folder`` hold and how many files there are (links are not followed; a file that goes while this looks counts for
    nothing). It stops counting past ``most_files`` files, which is over every cap already, and when ``stop`` is set. ``progress`` is told the
    running totals as it goes, so that a long walk is not read as less than it already found."""
    total = files = 0
    stack = [str(folder)]
    while stack and files <= most_files and not (stop and stop.is_set()):
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            found = entry.stat(follow_symlinks=False)
                            total += getattr(found, "st_blocks", 0) * 512 or found.st_size  # what the disk holds for it, where it says
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
        if progress:
            progress(total, files)
    return total, files


def tree_bytes(folder: Path) -> int:
    """The bytes the files under ``folder`` hold."""
    return measure(folder, sys.maxsize)[0]


def group_usage(leader: int) -> tuple[int, int] | None:
    """How many processes the run led by ``leader`` has (it and everything below it) and their resident memory, in bytes (psutil reads the process
    table the way the system does, inside a confined test run as well as outside it); (0, 0) when the leader is gone."""
    try:
        leading = psutil.Process(leader)
        every = [leading, *leading.children(recursive=True)]
    except psutil.NoSuchProcess:
        return 0, 0
    except (OSError, psutil.Error):
        return None
    count = rss = 0
    for proc in every:
        try:
            rss += proc.memory_info().rss
            count += 1
        except psutil.Error:
            continue  # it ended while this looked: it counts for nothing
    return count, rss


class Watch:
    """One run's caps, read at most once in ``POLL_S``; `breach` is the sentence that says which cap the run is over, or None.

    The scratch folder is walked in a thread of its own, one walk at a time, and `breach` reads what the last walk found: a run that writes millions
    of files makes the walk long and never makes the loop that watches the run (its cancel, its time limit) wait for it. Call `close` when the run is over."""

    def __init__(self, caps: Caps, group: int, scratch: Path, clock, also: Sequence[Path] = ()) -> None:
        self.caps, self.group, self.scratch, self.clock = caps, group, scratch, clock
        self.roots = [scratch, *also]
        """The folders the run writes: its scratch folder and whatever else is its own (the fence's temporary folder, outside the scratch one on a Mac)."""
        self.next = 0.0
        self.used = self.files = 0
        self.parts: dict[int, tuple[int, int]] = {}
        self.stop = threading.Event()
        self.walk: threading.Thread | None = None

    def close(self) -> None:
        """The run is over: a walk that is still going stops."""
        self.stop.set()

    def _seen(self, index: int, used: int, files: int) -> None:
        """A walk's running total for one folder: what the walk has found so far is at least what is true, and is shown at once."""
        self.parts[index] = (used, files)
        self.used, self.files = max(self.used, sum(u for u, _ in self.parts.values())), max(self.files, sum(f for _, f in self.parts.values()))

    def _walk(self) -> None:
        self.parts = {}
        done = []
        for index, folder in enumerate(self.roots):
            done.append(measure(folder, MOST_FILES, self.stop, lambda used, files, index=index: self._seen(index, used, files)))
            self.parts[index] = done[-1]
        self.used, self.files = sum(u for u, _ in done), sum(f for _, f in done)  # the whole walk's answer replaces what the last one said

    def _measure(self) -> None:
        if self.walk is None or not self.walk.is_alive():
            self.walk = threading.Thread(target=self._walk, name="shard-scratch-walk", daemon=True)
            self.walk.start()

    def breach(self) -> str | None:
        now = self.clock()
        if now < self.next:
            return None
        self.next = now + POLL_S
        if self.caps.disk:
            self._measure()
            if self.files > MOST_FILES:
                return f"the run's scratch folder holds more than {MOST_FILES} files"
            if self.used > self.caps.disk:
                return f"the run's scratch folder holds {self.used >> 20} MiB, over the {self.caps.disk >> 20} MiB it may"
        if sys.platform == "win32" or not (self.caps.processes or self.caps.memory):
            return None
        usage = group_usage(self.group)
        if usage is None:
            return None
        count, rss = usage
        if self.caps.processes and count > self.caps.processes:
            return f"the run has {count} processes at once, more than the {self.caps.processes} it may"
        if self.caps.memory and rss > self.caps.memory:
            return f"the run holds {rss >> 20} MiB of memory, over the {self.caps.memory >> 20} MiB it may"
        return None
