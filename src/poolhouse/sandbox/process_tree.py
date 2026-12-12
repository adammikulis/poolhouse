"""The processes one confined run has started, followed from the moment the run began.

macOS tells a process that it forked (``kqueue``, ``NOTE_FORK``) without saying which child it made, so
each notification is answered by listing the children of that process (``proc_listpids`` of libproc)
and following them in turn. A child that has ended by the time its parent's notification is read is
not listed, so a tree counts the forks it was told of: a tree in which nothing forked holds the one
process it started and nothing else (`Tree.sealed`). Where there is no kqueue or libproc, and for a
process that had already ended when it was first looked at, the tree is not complete. A tree also notes
when each of its processes began, so that a pid a later process took is told from the one a report named.

`end` ends every process of a tree, however its group or session changed since it started: a group kill reaches
only the members still in the group (a member that called ``setsid`` is not), so the end of a session walks the tree.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import logging
import os
import select
import signal
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import psutil

__all__ = ["Ended", "Tree", "end", "flush", "follow", "member", "release", "usage"]

logger = logging.getLogger("poolhouse.sandbox")

PPID_ONLY = 6
LISTED = 4096
"""Children listed at once; a process with more makes its tree not complete."""
KEPT = 65536
"""Processes one tree keeps; a run that starts more is not followed past them and its tree is not complete."""
GRACE_S = 10.0
"""Seconds after a process ended that its pid still counts as the tree's: the kernel's report of what it
refused can arrive after the process ended, and a pid is not given to another process at once."""
WATCHED = (getattr(select, "KQ_NOTE_FORK", 0) | getattr(select, "KQ_NOTE_EXIT", 0))
EXIT_STATUS = 0x04000000
"""``NOTE_EXITSTATUS`` of ``sys/event.h``, which ``select`` has no name for: the exit report carries the wait status, of any process of
this user and not only of a child."""
FOOTPRINT_WORD = 9
"""The word of ``rusage_info_v2`` that holds the memory the system charges a process (``ri_phys_footprint``, compressed pages included)."""
RUSAGE_V2 = 2
RUSAGE_WORDS = 64
CHILD_WORDS = range(12, 18)
"""The words of ``rusage_info_v2`` that count the children a process has waited for (``ri_child_*``)."""
PIDTBSDINFO = 3
PID_WORD = 3
"""The word of ``proc_bsdinfo`` that holds the pid it describes (``pbi_pid``)."""
PARENT_WORD = 4
"""The word of ``proc_bsdinfo`` that holds the parent's pid (``pbi_ppid``)."""
STATUS_WORD = 1
ZOMBIE = 5
"""The word of ``proc_bsdinfo`` that holds the process state (``pbi_status``), and its value for a process that has ended and not been waited for."""
POLL_S = 0.005
"""How often `end` looks again at the members it is waiting for."""


class _BsdInfo(ctypes.Structure):
    """``struct proc_bsdinfo`` of libproc: the ids, the name and the start time of a process."""

    _fields_: ClassVar = [("ids", ctypes.c_uint32 * 12), ("names", ctypes.c_char * 48), ("counts", ctypes.c_uint32 * 6),
                ("start_s", ctypes.c_uint64), ("start_us", ctypes.c_uint64)]


@dataclass(frozen=True, slots=True)
class Ended:
    """How the end of a tree went: ``survivors`` are the pids of members still alive that were not ended (the signal was refused, they
    did not end while the others did, or their start time was never read so a reused pid could not be told from them), and ``unseen`` says
    the tree was not complete, so a process the follower never saw may still be running."""

    survivors: tuple[int, ...] = ()
    unseen: bool = False

    @property
    def clean(self) -> bool:
        """Whether every process of the run is known to be gone."""
        return not self.survivors and not self.unseen


class Tree:
    """The processes of one run: the process it started and every descendant seen starting.
    ``complete`` is False when a process could not be followed from its start and ``forks`` counts the
    processes of the tree that forked (at least one for any fork; a count of notifications, not of children).
    ``killed_by`` holds each signal that ended a process of the tree."""

    def __init__(self, root: int) -> None:
        self.root = root
        self.complete = True
        self.forks = 0
        self.killed_by: set[int] = set()
        self._lock = threading.Lock()
        self._seen: dict[int, float | None] = {root: None}
        self._began: dict[int, float] = {}

    @property
    def sealed(self) -> bool:
        """Whether the tree is the one process it started: it was followed from the start and nothing in it forked."""
        return self.complete and not self.forks

    def __contains__(self, pid: object) -> bool:
        with self._lock:
            return self._held(pid, time.monotonic())

    def pids(self) -> list[int]:
        """Every pid the tree holds now: its members, and the ones that ended less than `GRACE_S` ago."""
        now = time.monotonic()
        with self._lock:
            return [pid for pid in self._seen if self._held(pid, now)]

    def holds_any(self, pids: Iterable[int]) -> bool:
        """Whether any of ``pids`` is in the tree."""
        now = time.monotonic()
        with self._lock:
            return any(self._held(pid, now) for pid in pids)

    def began(self, pid: int) -> float | None:
        """The time (seconds since the epoch) the process that last had ``pid`` in the tree began, or None when that is not known."""
        with self._lock:
            return self._began.get(pid)

    def begin(self, pid: int, when: float | None) -> None:
        """Note that the process now holding ``pid`` began at ``when``; None when that could not be read."""
        with self._lock:
            if when is None:
                self._began.pop(pid, None)
            else:
                self._began[pid] = when

    def holds_as_of(self, pid: int, when: float) -> bool:
        """Whether ``pid`` is in the tree as a process that began no later than ``when``."""
        with self._lock:
            began = self._began.get(pid)
            return self._held(pid, time.monotonic()) and began is not None and began <= when

    def add(self, pid: int) -> bool:
        """Put ``pid`` in the tree, again when an earlier process had it; False when the tree is full."""
        with self._lock:
            if pid not in self._seen and len(self._seen) >= KEPT:
                self._expire(time.monotonic())
                if len(self._seen) >= KEPT:
                    self.complete = False
                    return False
            self._seen[pid] = None
            return True

    def ended(self, pid: int) -> None:
        """Note that the process ``pid`` has ended; its pid stays the tree's for `GRACE_S`."""
        with self._lock:
            if pid in self._seen:
                self._seen[pid] = time.monotonic()

    def forked(self) -> None:
        """Note that a process of the tree forked."""
        with self._lock:
            self.forks += 1

    def _held(self, pid: object, now: float) -> bool:
        if pid not in self._seen:
            return False
        ended = self._seen[pid]
        return ended is None or now - ended <= GRACE_S

    def _expire(self, now: float) -> None:
        for pid in [pid for pid, ended in self._seen.items() if ended is not None and now - ended > GRACE_S]:
            del self._seen[pid]
            self._began.pop(pid, None)


class _Follower:
    """One kqueue, and a thread that reads it, for every tree followed in this process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._drain = threading.Lock()
        self._owners: dict[int, Tree] = {}
        self._queue: select.kqueue | None = None
        self._libproc: ctypes.CDLL | None = None
        self._ready = False

    def follow(self, root: int) -> Tree:
        """A `Tree` that grows with the descendants of ``root`` from now on."""
        tree = Tree(root)
        if not self._start():
            tree.complete = False
            return tree
        if not self._register(root, tree):
            tree.complete = False
            return tree
        if self._reaped_children(root):
            tree.forked()
        if not self._scan(root, tree):
            tree.complete = False
        return tree

    def release(self, tree: Tree) -> None:
        """Stop following the processes of ``tree``."""
        with self._lock:
            mine = [pid for pid, owner in self._owners.items() if owner is tree]
            for pid in mine:
                del self._owners[pid]
            queue = self._queue
        for pid in mine:
            with contextlib.suppress(OSError, ValueError):
                queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_DELETE)], 0, 0)

    def flush(self) -> None:
        """Take in every notification the kernel has queued, so that a fork or an exit that happened before the call is counted."""
        queue = self._queue
        if queue is None or not self._ready:
            return
        try:
            with self._drain:
                while events := queue.control(None, 64, 0):
                    for event in events:
                        self._handle(event)
        except (OSError, ValueError, ctypes.ArgumentError):
            if queue is self._queue:
                logger.exception("the processes of sandboxed runs are no longer followed")
                self._stop()

    def _start(self) -> bool:
        with self._lock:
            if self._ready:
                return True
            if not hasattr(select, "kqueue"):
                return False
            try:
                libproc = ctypes.CDLL("libproc.dylib", use_errno=True)
                libproc.proc_listpids.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int]
                libproc.proc_listpids.restype = ctypes.c_int
                libproc.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
                libproc.proc_pid_rusage.restype = ctypes.c_int
                libproc.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
                libproc.proc_pidinfo.restype = ctypes.c_int
                self._queue = select.kqueue()
            except (OSError, AttributeError) as exc:
                logger.warning("the processes of a sandboxed run cannot be followed: %s", exc)
                return False
            self._libproc = libproc
            self._ready = True
            threading.Thread(target=self._read, args=(self._queue,), daemon=True, name="process-tree").start()
            return True

    def _register(self, pid: int, tree: Tree) -> bool:
        """Ask to be told when ``pid`` forks or exits; False when it has already ended."""
        with self._lock:
            self._owners[pid] = tree
        tree.begin(pid, self._began(pid))
        def ask(flags: int) -> None:
            self._queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_CLEAR, flags)], 0, 0)
        try:
            try:
                ask(WATCHED | EXIT_STATUS)
            except PermissionError:   # a process whose exit status this one may not read is followed all the same
                ask(WATCHED)
        except OSError:
            with self._lock:
                if self._owners.get(pid) is tree:
                    del self._owners[pid]
            tree.ended(pid)
            return False
        return True

    def _info(self, pid: int) -> _BsdInfo | None:
        """What libproc says of the process ``pid``; None when there is none."""
        info = _BsdInfo()
        if self._libproc.proc_pidinfo(pid, PIDTBSDINFO, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
            return None
        return info if info.ids[PID_WORD] == pid else None

    def _began(self, pid: int) -> float | None:
        """When the process ``pid`` began; None when it has ended or cannot be read."""
        info = self._info(pid)
        return None if info is None else info.start_s + info.start_us / 1e6

    def _alive(self, pid: int, tree: Tree) -> bool | None:
        """Whether ``pid`` is still the live process the tree noted: True for it, False when it has ended (a process that has ended
        and not been waited for has) or a later process took the pid, None when it is alive and the tree never read when its process began."""
        info = self._info(pid)
        if info is None or info.ids[STATUS_WORD] == ZOMBIE:
            return False
        noted = tree.began(pid)
        return None if noted is None else noted == info.start_s + info.start_us / 1e6

    def usage(self, tree: Tree) -> list[tuple[int, int]]:
        """Each live member of ``tree`` with its memory footprint in bytes, once every fork and exit reported so far is taken in; empty
        where nothing is followed."""
        if not self._start():
            return []
        self.flush()
        found = []
        for pid in tree.pids():
            words = (ctypes.c_uint64 * RUSAGE_WORDS)()
            if self._alive(pid, tree) and self._libproc.proc_pid_rusage(pid, RUSAGE_V2, words) == 0:
                found.append((pid, words[FOOTPRINT_WORD]))
        return found

    def member(self, tree: Tree, pid: int) -> bool:
        """Whether the live process ``pid``, or one above it, is the process the tree noted under that pid (see `member`)."""
        if not self._start():
            return pid in tree
        self.flush()
        seen: set[int] = set()
        while pid > 1 and pid not in seen:
            if pid in tree and self._alive(pid, tree):
                return True
            info = self._info(pid)
            if info is None:
                return False
            seen.add(pid)
            pid = info.ids[PARENT_WORD]
        return False

    def end(self, tree: Tree, stalled: float) -> Ended:
        """End every process of ``tree``: stop each member, and list again until a pass finds none that is new, so that none forks
        while the others are ended; kill each; wait until none is alive. A member is signalled only while its pid and start time are
        the ones the tree noted. The wait gives up on the members left once none has ended for ``stalled`` seconds."""
        if not self._start():
            return Ended(tuple(tree.pids()), True)
        self.flush()
        tried: set[int] = set()
        while self._stop_pass(tree, tried):
            pass
        for pid in tried:
            self._signal(pid, tree, signal.SIGKILL)
        return Ended(tuple(self._wait(tree, stalled)), not tree.complete)

    def _stop_pass(self, tree: Tree, tried: set[int]) -> bool:
        """Stop the members not tried yet, after taking in the children of those that were; whether there were any."""
        for pid in [*tried]:
            self._adopt(pid, tree)
        fresh = [pid for pid in tree.pids() if pid not in tried and self._alive(pid, tree)]
        tried.update(fresh)
        for pid in fresh:
            self._signal(pid, tree, signal.SIGSTOP)
            self._adopt(pid, tree)
        return bool(fresh)

    def _adopt(self, parent: int, tree: Tree) -> None:
        """Put the children of ``parent`` the tree does not hold in it, with the time each began."""
        children = self._children(parent)
        if children is None:
            tree.complete = False
            return
        for child in children:
            began = self._began(child)
            if began is not None and tree.began(child) != began and tree.add(child):
                tree.begin(child, began)

    def _signal(self, pid: int, tree: Tree, which: signal.Signals) -> bool:
        """Send ``which`` to ``pid`` if it is still the process the tree noted; whether it was delivered."""
        if not self._alive(pid, tree):
            return False
        try:
            os.kill(pid, which)
        except (ProcessLookupError, PermissionError):
            return False
        return True

    def _wait(self, tree: Tree, stalled: float) -> list[int]:
        """The members still alive once every one that can be has ended: those never identified, and those that did not end while
        the others did for ``stalled`` seconds."""
        left = [pid for pid in tree.pids() if self._alive(pid, tree)]
        fewest, since = len(left), time.monotonic()
        while left:
            time.sleep(POLL_S)
            left = [pid for pid in left if self._alive(pid, tree)]
            if len(left) < fewest:
                fewest, since = len(left), time.monotonic()
            elif time.monotonic() - since > stalled:
                break
        return sorted({*left, *(pid for pid in tree.pids() if self._alive(pid, tree) is None)})

    def _reaped_children(self, pid: int) -> bool:
        """Whether ``pid`` has waited for a child already, or that cannot be told."""
        words = (ctypes.c_uint64 * RUSAGE_WORDS)()
        if self._libproc.proc_pid_rusage(pid, RUSAGE_V2, words) != 0:
            return True
        return any(words[word] for word in CHILD_WORDS)

    def _children(self, pid: int) -> list[int] | None:
        """The processes whose parent is ``pid``; None when the list was cut short."""
        found = (ctypes.c_int * LISTED)()
        size = self._libproc.proc_listpids(PPID_ONLY, pid, found, ctypes.sizeof(found))
        if size >= ctypes.sizeof(found):
            return None
        return [found[i] for i in range(max(size, 0) // ctypes.sizeof(ctypes.c_int))]

    def _following(self, pid: int, tree: Tree) -> bool:
        with self._lock:
            return self._owners.get(pid) is tree

    def _scan(self, parent: int, tree: Tree) -> bool:
        """Follow ``parent``'s children and theirs; False when a list was cut short."""
        work, whole = [parent], True
        while work:
            listed = self._children(work.pop())
            if listed is None:
                whole = False
                continue
            if listed:
                tree.forked()
            for child in listed:
                if not self._following(child, tree) and tree.add(child) and self._register(child, tree):
                    work.append(child)
        return whole

    def _handle(self, event: select.kevent) -> None:
        with self._lock:
            tree = self._owners.get(event.ident)
            if event.fflags & select.KQ_NOTE_EXIT:
                self._owners.pop(event.ident, None)
        if tree is None:
            return
        if event.fflags & select.KQ_NOTE_EXIT:
            if event.fflags & EXIT_STATUS and os.WIFSIGNALED(event.data):
                tree.killed_by.add(os.WTERMSIG(event.data))
            tree.ended(event.ident)
        if event.fflags & select.KQ_NOTE_FORK:
            tree.forked()
            if not self._scan(event.ident, tree):
                tree.complete = False

    def _read(self, queue: select.kqueue) -> None:
        while queue is self._queue and self._ready:
            try:
                select.select([queue], [], [])
            except (OSError, ValueError):
                if queue is self._queue:
                    logger.exception("the processes of sandboxed runs are no longer followed")
                    self._stop()
                return
            self.flush()

    def _stop(self) -> None:
        """Mark every tree still followed as not complete and start afresh at the next `follow`."""
        with self._lock:
            for tree in self._owners.values():
                tree.complete = False
            self._owners.clear()
            self._ready = False
            queue, self._queue = self._queue, None
        if queue is not None:
            with contextlib.suppress(OSError, ValueError):
                queue.close()


class _ProcFollower(_Follower):
    """Linux: the system's process table instead of a kqueue. A tree is the process and every descendant listed when `follow` is called and
    when `end` walks it, so a process that has left its parent (ended, reparented) before either is not seen; in a bubblewrap namespace there is
    none, since the namespace's own first process takes every orphan and is itself a descendant. The tree is ended as on macOS: every member is
    stopped, the children of those stopped are listed again until a pass finds none new, and then each is killed. A member is signalled only
    while its pid and start time are the ones the tree noted, the start time being what the system's process table says."""

    def _start(self) -> bool:
        return True

    def follow(self, root: int) -> Tree:
        tree = Tree(root)
        began = self._began(root)
        tree.begin(root, began)
        if began is None:
            tree.ended(root)
            tree.complete = False
            return tree
        work = [root]
        while work:
            children = self._children(work.pop())
            if children is None:
                tree.complete = False
                continue
            if children:
                tree.forked()
            for child in children:
                when = self._began(child)
                if when is not None and tree.add(child):
                    tree.begin(child, when)
                    work.append(child)
        return tree

    def usage(self, tree: Tree) -> list[tuple[int, int]]:
        return []

    def member(self, tree: Tree, pid: int) -> bool:
        seen: set[int] = set()
        while pid > 1 and pid not in seen:
            if pid in tree and self._alive(pid, tree):
                return True
            seen.add(pid)
            parent = self._stat(pid, 1)
            if parent is None:
                return False
            pid = int(parent)
        return False

    @staticmethod
    def _stat(pid: int, field: int) -> str | None:
        """The ``field``th word after the state letter of ``/proc/PID/stat`` (0 is the state, 1 the parent, 19 the start in clock ticks since
        boot), or None when the process is not there. The name is in parentheses and may hold spaces: the words are those after the last one."""
        try:
            text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        words = text.rpartition(")")[2].split()
        return words[field] if len(words) > field else None

    def _began(self, pid: int) -> float | None:
        ticks = self._stat(pid, 19)
        return None if ticks is None else round(_boot_epoch() + int(ticks) / os.sysconf("SC_CLK_TCK"), 3)

    def _alive(self, pid: int, tree: Tree) -> bool | None:
        began = self._began(pid)
        if began is None or self._stat(pid, 0) in ("Z", "X"):
            return False
        noted = tree.began(pid)
        return None if noted is None else noted == began

    def _children(self, pid: int) -> list[int] | None:
        try:
            return [child.pid for child in psutil.Process(pid).children()]
        except psutil.NoSuchProcess:
            return []
        except psutil.Error:
            return None


@functools.lru_cache(maxsize=1)
def _boot_epoch() -> float:
    """When this computer started, as the clock of this process reads it: fixed once, so that a start time read twice is the same number."""
    return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)


_FOLLOWER = _ProcFollower() if sys.platform.startswith("linux") else _Follower()


def follow(root: int) -> Tree:
    """The `Tree` of the process ``root`` and of every process it, or they, start from now on."""
    return _FOLLOWER.follow(root)


def release(tree: Tree) -> None:
    """Stop following the processes of ``tree``."""
    _FOLLOWER.release(tree)


def flush() -> None:
    """Take in every fork and exit the kernel has reported so far."""
    _FOLLOWER.flush()


def member(tree: Tree, pid: int) -> bool:
    """Whether the live process ``pid`` is of ``tree``: one the tree noted that began when it noted, or a child of one at any depth (the kernel's
    report of a fork may still be on its way). A later process that took the pid of an ended member is none. Where nothing is followed, only the
    pids the tree holds."""
    return _FOLLOWER.member(tree, pid)


def usage(tree: Tree) -> list[tuple[int, int]]:
    """The live processes of ``tree``, each with its memory footprint in bytes (see `_Follower.usage`)."""
    return _FOLLOWER.usage(tree)


def end(tree: Tree, *, stalled: float) -> Ended:
    """End every process of ``tree`` (see `_Follower.end`); ``stalled`` is the seconds without a member ending that make the wait
    give up, which the caller derives from what it measured, and there is no default."""
    return _FOLLOWER.end(tree, stalled)
