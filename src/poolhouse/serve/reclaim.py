"""Stop a model server nobody is using, so the memory it holds goes back.

A server holds its weights and every slot's cache for as long as it runs, and a machine
that answered one question at nine o'clock is still carrying ninety gigabytes at five. What
is missing is not a way to stop one -- that is the broker's `drop` -- it is knowing
which one nobody wants.

**Idleness is asked, not remembered by whoever asked last.** Writing down "last used"
would only be as reliable as every caller remembering to write it, and an adopted server
has no caller here at all. So a server is asked instead: ``GET /slots`` says whether any
slot is processing right now, and a port not *seen* busy since it was looked at is idle for
that long. That never mistakes a long single answer for idleness, because the slot is
processing throughout.

**What the looks find is kept, so a later pass is not starting from nothing.** One look can
only ever report zero, which would make a single pass useless against any real threshold.
So each look writes what it saw (`state_path()`) and idleness adds up across looks.

**A gap in the looking is a gap in the evidence.** Only an interval short enough to be an
observation counts (`TRUST_S`): a server not seen busy at nine and not seen busy at five was
not therefore idle all day, and crediting that gap would stop a server somebody used at
noon. A longer gap starts the clock again, so a pass after a silent afternoon reports
nearly nothing and stops nothing, while a machine whose daemon has been looking every
minute can act at once.

A server that does not answer at all is left alone. Not answering is a reason to look at a
machine, not a reason to kill something on it.

    with watching(older_than=300):   # a thread, looking every minute
        ...
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import home
from poolhouse.files import write_json
from poolhouse.ownership import same_process
from poolhouse.serve import inuse

__all__ = [
    "TRUST_S",
    "Idleness",
    "busy_now",
    "reclaim_idle",
    "state_path",
    "watching",
]

#: How often the watcher looks, unless told otherwise.
EVERY_S = 60.0

#: The longest gap between two looks that still counts as having watched. Anything longer
#: is time nobody observed, and starts the clock again.
TRUST_S = 300.0


class _Default:
    """Stands for "the usual file", so ``state=None`` can mean "keep nothing"."""


DEFAULT = _Default()


def state_path() -> Path:
    """Where the looks are kept, so a later pass is not starting from nothing."""
    return home.moved("idle.json")


def all_busy(base_url: str, *, timeout: float = 2.0) -> bool:
    """Whether every slot on this server is processing, so a request now would wait for one; False when the server does not say."""
    states = _slot_states(base_url, timeout)
    return bool(states) and all(states)


def busy_now(base_url: str, *, timeout: float = 2.0) -> bool | None:
    """Whether any slot on this server is processing. None when it does not say.

    llama.cpp's ``/slots`` is a list, one entry a slot, each carrying ``is_processing``.
    A build served with ``--no-slots``, or anything else on the port, says nothing -- and
    nothing is not idle.
    """
    states = _slot_states(base_url, timeout)
    return any(states) if states else None


def _slot_states(base_url: str, timeout: float) -> list[bool]:
    """``is_processing`` of each slot ``/slots`` lists with one; empty when the server does not say."""
    from poolhouse.http import Options, ServerError, request_json

    try:
        slots = request_json(f"{base_url.rstrip('/')}/slots", options=Options(timeout=timeout))
    except ServerError:
        return []
    if not isinstance(slots, list):
        return []
    return [slot["is_processing"] for slot in slots if isinstance(slot, Mapping) and isinstance(slot.get("is_processing"), bool)]


class Idleness:
    """How long each server has gone without being seen busy.

    Every look is written to ``state`` and idleness adds up across looks, but only over
    intervals no longer than ``trust``: a gap in the looking is a gap in the evidence, and
    cannot count towards stopping anything.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time,
                 probe: Callable[[str], bool | None] = busy_now,
                 state: Path | str | _Default | None = DEFAULT,
                 trust: float = TRUST_S) -> None:
        self.clock = clock
        self.probe = probe
        self.trust = trust
        if isinstance(state, _Default):
            state = state_path()
        self.state = Path(state) if state is not None else None
        self.seen: dict[int, dict[str, float]] = self._read()

    def _read(self) -> dict[int, dict[str, float]]:
        if self.state is None:
            return {}
        try:
            held = json.loads(self.state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out: dict[int, dict[str, float]] = {}
        for port, row in (held.items() if isinstance(held, dict) else ()):
            if isinstance(row, Mapping) and str(port).isdigit():
                out[int(port)] = {"idle": float(row.get("idle") or 0.0),
                                  "looked": float(row.get("looked") or 0.0)}
        return out

    def _write(self) -> None:
        if self.state is None:
            return
        # a reading that cannot be kept is still a reading
        with contextlib.suppress(OSError):
            write_json(self.state,
                       {str(p): self.seen[p] for p in sorted(self.seen, key=str)})

    def look(self, servers: Mapping[int, Mapping[str, Any]]) -> dict[int, float]:
        """``{port: seconds idle}`` for every server that answered. One that did not is
        left out, and a port that has gone is forgotten."""
        now = self.clock()
        idle: dict[int, float] = {}
        for port, entry in servers.items():
            where = str(entry.get("base_url") or f"http://127.0.0.1:{port}")
            busy = self.probe(where)
            if busy is None:
                continue
            row = self.seen.setdefault(port, {"idle": 0.0, "looked": now})
            watched = now - row["looked"]
            row["idle"] = 0.0 if (busy or watched > self.trust) else row["idle"] + watched
            row["looked"] = now
            idle[port] = row["idle"]
        for gone in set(self.seen) - set(servers):
            self.seen.pop(gone, None)
        self._write()
        return idle


def _recorded() -> dict[int, dict]:
    from poolhouse.ownership import recorded_servers

    return {port: entry for port, entry in recorded_servers().items()
            if not entry.get("unmanaged")}


def _stop(port: int, entry: Mapping[str, Any]) -> bool:
    """Stop the server on ``port``. True when a process was ended. A record whose process is no longer the server it was
    written for is forgotten, and that process is left alone."""
    from poolhouse.platform import stop_pid
    from poolhouse.serve.manager import default_manager

    pid = entry.get("pid")
    if inuse.why_in_use(port, entry, default_manager().state_file):
        return False
    if isinstance(pid, int) and pid > 0:
        if not same_process(dict(entry)):
            default_manager().drop_record(port, pid)
            return False
        inuse.stopped(port, pid, "idle past the reclaim time, nothing holds it and no request is on it")
        stop_pid(pid)
    return default_manager().reclaim(int(port)) or isinstance(pid, int)


def reclaim_idle(*, older_than: float, idleness: Idleness | None = None,
                 servers: Callable[[], Mapping[int, Mapping[str, Any]]] = _recorded,
                 stop: Callable[[int, Mapping[str, Any]], bool] = _stop,
                 say: Callable[[str], None] = lambda _line: None) -> list[int]:
    """Stop every recorded server idle for longer than ``older_than`` seconds.

    Returns the ports stopped. ``idleness`` carries the clocks between calls; without one
    a fresh reading is taken, which can only report zero, so a caller that means to reclaim
    keeps its own.
    """
    if older_than <= 0:
        return []
    held = dict(servers())
    idle = (idleness or Idleness()).look(held)
    stopped: list[int] = []
    for port, seconds in sorted(idle.items()):
        if seconds < older_than:
            continue
        entry = held.get(port) or {}
        model = str(entry.get("model") or "")
        if stop(port, entry):
            stopped.append(port)
            say(f"reclaimed port {port} after {seconds:.0f}s idle"
                + (f" ({model.rsplit('/', 1)[-1]})" if model else ""))
    return stopped


@dataclass(frozen=True, slots=True)
class WatchHooks:
    servers: Callable[[], Mapping[int, Mapping[str, Any]]] = _recorded
    stop: Callable[[int, Mapping[str, Any]], bool] = _stop
    say: Callable[[str], None] = lambda _line: None


DEFAULT_WATCH_HOOKS = WatchHooks()


@contextmanager
def watching(*, older_than: float, every: float = EVERY_S,
             idleness: Idleness | None = None,
             hooks: WatchHooks = DEFAULT_WATCH_HOOKS) -> Iterator[threading.Event]:
    """Reclaim idle servers periodically and return the event that stops the watcher."""
    done = threading.Event()
    watcher = idleness or Idleness()

    def loop() -> None:
        while not done.is_set():
            try:
                reclaim_idle(older_than=older_than, idleness=watcher, servers=hooks.servers,
                             stop=hooks.stop, say=hooks.say)
            except Exception as why:  # noqa: BLE001 - a watcher that dies stops watching
                hooks.say(f"reclaim: {type(why).__name__}: {why}")
            done.wait(every)

    thread = threading.Thread(target=loop, name="poolhouse-reclaim", daemon=True)
    thread.start()
    try:
        yield done
    finally:
        done.set()
        thread.join(timeout=max(1.0, min(every, 5.0)))
