"""Whose turn a model's slots are: one agent works on each slot, the others wait in line, first come first served.

Every agent that wants a model keeps a ticket, a file under the state root that it holds a kernel lock on (`lock.only_one`) while it waits and
works. A ticket whose process ended in any way is unlocked, and whoever looks next removes it: no daemon, no person and no time limit.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from poolhouse import home, lock
from poolhouse.files import read_json, write_json
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission
from poolhouse.serve.matching import model_matches

__all__ = ["Ticket", "line", "slots", "taken", "turn"]

LOOK_S = 0.5


@dataclass(frozen=True, order=True)
class Ticket:
    """One agent in line; tickets sort holders first, then those that wait by when they were started."""

    waiting: bool
    since: float
    name: str


def slots(model: str) -> int:
    """The slots of the server up with ``model``; 1 while none says, so one agent starts it and the others then see what it has."""
    return max([int(entry.get("parallel") or 1) for entry in recorded_servers().values()
                if not entry.get("embedding") and model_matches(str(entry.get("model") or ""), model) and admission.live(entry)] or [1])


def _folder() -> Path:
    path = home.state("delegate-queue")   # stored state, kept under its old name: a runtime from before the rename may hold a ticket here
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


@contextlib.contextmanager
def _order() -> Iterator[Path]:
    """The line, read or changed by one process at a time."""
    folder = _folder()
    with lock.only_one(folder / "order.lock", timeout=60, announce=lambda _line: None):
        yield folder


def _drop(ticket: Path) -> None:
    for path in (ticket, ticket.with_suffix(".json")):
        path.unlink(missing_ok=True)


def _line(folder: Path, model: str) -> list[Ticket]:
    found = []
    for path in folder.glob("*.ticket"):
        if not lock.held_by(path):   # its process is gone
            _drop(path)
            continue
        row = read_json(path.with_suffix(".json"), {})
        other = str(row.get("model") or "")
        if model_matches(other, model) or model_matches(model, other):
            found.append(Ticket(not row.get("held"), float(row.get("since") or 0), path.stem))
    return sorted(found)


def line(model: str) -> list[Ticket]:
    """The agents that hold or wait for a slot of ``model``, in their order."""
    with _order() as folder:
        return _line(folder, model)


def taken(model: str) -> str:
    """Why an agent started now would wait for a slot of ``model``; empty while one is free."""
    found = line(model)
    return f"{found[0].name} is running; one agent at a time on each of the model's slots" if len(found) >= slots(model) else ""


@contextlib.contextmanager
def turn(model: str, name: str, since: float, told: Callable[[int], None]) -> Iterator[None]:
    """Hold a slot of ``model`` as agent ``name`` for the block, after those ahead of it. ``told`` hears its position in the queue (1 is next)
    when it has to wait and each time that changes."""
    ticket = _folder() / f"{name}.ticket"
    row = {"model": model, "since": since, "held": False}
    try:
        with contextlib.ExitStack() as kept:
            with _order():
                write_json(ticket.with_suffix(".json"), row)
                kept.enter_context(lock.only_one(ticket, wait=False))
            said = 0
            while True:
                with _order() as folder:
                    found = _line(folder, model)
                    ahead = next(at for at, each in enumerate(found) if each.name == name)
                    if ahead < slots(model):
                        write_json(ticket.with_suffix(".json"), {**row, "held": True})
                        break
                position = ahead - sum(not each.waiting for each in found) + 1
                if position != said:
                    told(position)
                    said = position
                time.sleep(LOOK_S)
            yield
    finally:
        with _order():
            _drop(ticket)
