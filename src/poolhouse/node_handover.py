"""A node supervisor that runs older code than the selected runtime hands its node to a successor that runs that runtime
(`node_supervise`).

The successor is started first and says it waits for the supervisor lock before anything ends, so one that cannot start leaves the
node supervised. Its stop request is in place before it says so: a stop asked at any moment reaches whoever is left. POSIX then ends
the waiting one and, the node ended, replaces this process in place, keeping the pid a stop signals. Windows has no exec in place, so
there the waiting one takes over once this process has let the lock go. Either way the one that goes on never makes the state folder,
so a folder removed meanwhile stays removed.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from poolhouse import jobs, runtime, runtime_age, runtime_git, runtime_source, runtime_store
from poolhouse.files import read_json, write_json
from poolhouse.lock import Busy, held_by, only_one
from poolhouse.platform import is_windows

WAITING = "successor.json"
"""Where a successor says it waits: the token it was started with."""
LOG = "supervisor.log"
EVERY_S = 2.0
RETRY_S = 30.0
"""A runtime a handover to which failed is not tried again for this long; one selected since is tried at the next look."""
START_S = 60.0
"""A successor says it waits within this long of its start."""
TAKEOVER_S = 60.0
"""A waiting successor gets the lock within this long, the node of the supervisor before it ended meanwhile."""
POLL_S = 0.1


class Handover:
    """One supervisor's way to its successor: `look` while it watches its node, `take_over` once that node is ended."""

    def __init__(self, state: Path, words: list[str], updating: threading.Lock, serving: Callable[[Path, int], bool],
                 note: Callable[[str], None]) -> None:
        """``words`` start the successor (``python -m poolhouse.node_launch`` ones); ``updating`` is held while an update runs;
        ``serving(prefix, pid)`` says that the node ``pid`` answers and is what the runtime at ``prefix`` gives."""
        self.ready = False
        self._state, self._words, self._updating, self._serving, self._note = state, words, updating, serving, note
        self._next = 0.0
        self._gave_up: tuple[Path | None, float] = (None, 0.0)
        self._held = contextlib.ExitStack()
        self._command: list[str] = []
        self._successor: subprocess.Popen | None = None

    def look(self, node: subprocess.Popen, stopping: Callable[[], bool]) -> bool:
        """Whether a successor is ready and ``node`` may be ended for it; looked at every `EVERY_S` of the supervisor's loop. An update
        that runs, a node change or publication in progress and a node that is not what the selected runtime gives each mean not now."""
        if time.monotonic() < self._next:
            return False
        self._next = time.monotonic() + EVERY_S
        if stopping() or not runtime_age.is_older() or not self._updating.acquire(blocking=False):
            return False
        try:
            self.ready = self._prepare(node, stopping)
        except (Busy, runtime_source.DeployError):   # a swap or a publication took the cutover boundary: look again
            pass
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self._give_up(f"cannot hand over to the selected runtime: {exc}")
        finally:
            if not self.ready:
                self._release()
        return self.ready

    def take_over(self, stopping: Callable[[], bool]) -> bool:
        """With the node ended: True when this supervisor is to end, False to go on supervising. On POSIX it does not return at all
        when the successor takes this process's place."""
        self.ready = False
        try:
            if not is_windows():
                _become(self._command, stopping)
                return True
            if stopping():
                _end(self._successor)
            elif self._successor.poll() is not None:
                raise OSError("it ended while it waited")
            self._held.close()   # the update lock stays taken: no update starts in the moment this process still runs
            return True
        except OSError as exc:
            self._give_up(f"cannot hand over to the selected runtime: {exc}")
            self._release()
            return False

    def _prepare(self, node: subprocess.Popen, stopping: Callable[[], bool]) -> bool:
        """Start the successor when one is due and, it having said it waits, hold the cutover boundary."""
        source = runtime_store.read_state().get("checkout")
        boundary = runtime_git.boundary(Path(source)) if isinstance(source, str) and source else None
        if boundary is not None and held_by(boundary):
            return False
        prefix = runtime.selection_prefix()
        if prefix == self._gave_up[0] and time.monotonic() < self._gave_up[1]:
            return False
        if not self._due(prefix, node):
            return False
        chosen = runtime.available()   # never the interpreter this process has: a runtime that fails verification is waited for
        if chosen is None:
            self._give_up(f"the runtime at {prefix} fails verification; this supervisor goes on")
        if chosen is None or chosen.prefix != prefix:
            return False
        token = uuid.uuid4().hex
        self._command = [*jobs.module_command("poolhouse.node_launch", self._words, chosen=chosen), "--succeed", token]
        self._successor = _start(self._state, self._command, token, lambda: stopping() or node.poll() is not None)
        if self._successor is None:
            if not stopping() and node.poll() is None:
                self._give_up(f"the successor from {prefix} did not start; this supervisor goes on (see {self._state / LOG})")
            return False
        self._note(f"handing over to the runtime at {prefix}")
        if not is_windows():
            _end(self._successor)   # it has shown that it starts; this process is the one that becomes it
            self._successor = None
        if boundary is not None:   # no node change and no publication from this look until the node has ended
            self._held.enter_context(only_one(boundary, wait=False, note="node supervisor handover"))
        return self._due(prefix, node) and not stopping()

    def _give_up(self, why: str) -> None:
        self._gave_up = (runtime.selection_prefix(), time.monotonic() + RETRY_S)
        self._note(why)

    def _due(self, prefix: Path | None, node: subprocess.Popen) -> bool:
        """Whether ``prefix`` is still the selected runtime, is not rejected and is what ``node`` runs."""
        return (prefix is not None and prefix == runtime.selection_prefix() and not runtime_store.rejected(prefix)
                and self._serving(prefix, node.pid))

    def _release(self) -> None:
        if self._successor is not None:
            _end(self._successor)
            self._successor = None
        self._held.close()
        self._updating.release()


def _start(state: Path, command: list[str], token: str, abandoned: Callable[[], bool]) -> subprocess.Popen | None:
    """Start the successor ``command``: the process once it says it waits with ``token``, None (with it ended) when it does not."""
    with (state / LOG).open("ab") as out:   # its folder is never made: a state folder that is gone stays gone
        child = jobs.launch(command, log=out, env=runtime.environment(), hidden=True)
    until = time.monotonic() + START_S
    while time.monotonic() < until and child.poll() is None and not abandoned():
        said = read_json(state / WAITING, {})
        if isinstance(said, dict) and said.get("token") == token:
            return child
        time.sleep(POLL_S)
    _end(child)
    return None


def _end(child: subprocess.Popen) -> None:
    """End a successor this process started, with everything below it, and collect it."""
    if child.poll() is None:
        jobs.stop_group(child, grace_s=1.0)
    child.wait()


def _become(command: list[str], stopping: Callable[[], bool]) -> None:
    """Replace this process with ``command`` (POSIX), keeping its pid. Until the new program can hear a stop, one ends the process
    outright: the node is ended by now, so nothing is left running. Returns, replacing nothing, when a stop was already asked."""
    previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)   # a stop already delivered is heard before this returns
    try:
        if not stopping():
            sys.stdout.flush()
            sys.stderr.flush()
            os.execve(command[0], command, runtime.environment())  # noqa: S606 - the verified runtime's interpreter, no shell
    finally:
        signal.signal(signal.SIGTERM, previous)


def wait_turn(state: Path, lock: Path, token: str, stopping: Callable[[], bool]) -> bool:
    """A successor's side, its stop request already in place: say that it waits, then wait for the supervisor before it to let
    ``lock`` go. False when a stop is asked first or the lock is not let go within `TAKEOVER_S`."""
    if stopping():
        return False
    write_json(state / WAITING, {"token": token, "pid": os.getpid()})
    until = time.monotonic() + TAKEOVER_S
    while time.monotonic() < until and not stopping():
        if not held_by(lock):
            return True
        time.sleep(POLL_S)
    return False
