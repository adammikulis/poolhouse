"""Freeing the graphics card: the one release behind ``poolhouse-serve down`` and the app's Stop buttons.

A model server of this machine is held by leases: a hold of ``poolhouse-serve up`` (its holder process asks the broker), or a lease a
process takes from the broker itself (the app, a harness), or only a record when no broker holds it. Freeing a server ends every one of
them, whoever holds it and whether or not the holder still runs, and stops the server through the broker. What is freed is said, lease
by lease, with the holder's pid and whether that process had already ended.

Only this machine is asked: the servers of the broker this machine uses, the records of this machine and the holds under its state.
A lease of the lease table that belongs to no server here, or to another device, is not reached. A caller that is an agent never takes a
server from under a holder that still runs, or from a request in progress, and never signals the holder of an `up` that is not its own
(`_own`): such a server is left running, with who holds it. A holder that has ended is never one.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from poolhouse import caller
from poolhouse.ownership import recorded_servers
from poolhouse.serve import holding, ops, provenance
from poolhouse.serve.broker import BrokerError
from poolhouse.serve.matching import model_matches
from poolhouse.serve.process import pid_exists

__all__ = ["Freed", "free"]

_LEASE_ID = re.compile(r"[0-9a-f]{8,32}")


def _is_port(word: str) -> bool:
    """Whether ``word`` names a port: digits within the port range. A lease id's first eight characters may be all digits, and are then
    far past it."""
    return word.isdigit() and int(word) <= 65535


@dataclass(frozen=True, slots=True)
class Freed:
    """What freeing one server did: ``lines`` to say, ``warnings`` to say on the error stream, whether the server runs on (``left``) and
    whether that is a failure to stop it rather than a choice (``failed``)."""

    port: int
    lines: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    left: bool = False
    failed: bool = False

    @property
    def code(self) -> int:
        return 2 if self.failed else 1 if self.left else 0


@dataclass
class _Held:
    """A server of this machine as the broker, the records and the holds name it."""

    port: int
    model: str
    leases: list[dict[str, Any]] = field(default_factory=list)
    holds: list[holding.Hold] = field(default_factory=list)

    def named(self, word: str) -> bool:
        if not word:
            return True
        if _is_port(word):
            return self.port == int(word)
        return (any(hold.id == word for hold in self.holds)
                or (bool(_LEASE_ID.fullmatch(word)) and any(str(one["lease"]).startswith(word) for one in self.leases))
                or model_matches(self.model, word))

    def freed(self) -> list[str]:
        """The leases of the broker on this server that are not a hold's own, in words (a hold's release names its own)."""
        own = {hold.pid for hold in self.holds}
        return [f"freed {_said(one)}" for one in self.leases if int(one["pid"]) not in own]


def _holding(manager: Any) -> list[_Held]:
    """Every server of this machine that something holds, then every lease still queued."""
    found: dict[int, _Held] = {}
    try:
        rows = manager.broker.snapshot()["servers"]
    except (BrokerError, OSError, ValueError, KeyError):
        rows = []   # no broker answers: the records and the holds are what there is
    for row in rows:
        found[int(row["port"])] = _Held(int(row["port"]), str(row["model"]), list(row["holders"]))
    for port, entry in recorded_servers(manager.state_file).items():
        found.setdefault(port, _Held(port, str(entry.get("model") or "")))
    queued = []
    for hold in holding.holds():
        if hold.port:
            found.setdefault(hold.port, _Held(hold.port, hold.model)).holds.append(hold)
        else:
            queued.append(_Held(0, hold.model, holds=[hold]))
    return [*(found[port] for port in sorted(found)), *queued]


def _said(one: dict[str, Any]) -> str:
    """A lease in words: its id, its holder, and that the holder's process had ended when it has."""
    pid = int(one["pid"])
    return (f"lease {str(one['lease'])[:8]} of pid {pid}" + (f" ({one['label']})" if one.get("label") else "")
            + ("" if pid_exists(pid) else ", whose process had ended"))


def free(target: str = "", *, root: Any = None, manager: Any = None, wait_s: float = 30.0) -> list[Freed]:
    """Free the servers ``target`` names: a lease id (``poolhouse-serve leases`` shows its first eight characters), a port, or part of a
    model name; nothing named is every server of this machine. One `Freed` per server, none when nothing is held for ``target``.
    ``wait_s`` bounds the wait for each `up` holder to end once it is signalled (the server's own stop waits `stopping.END_WAIT_S`)."""
    word = (target or "").strip()
    manager = manager or ops.manager_for()
    chosen = [one for one in _holding(manager) if one.named(word)]
    if not chosen and _is_port(word):
        chosen = [_Held(int(word), "")]   # `ops.down` says what is, or is not, on that port
    return [_free(one, manager, root, wait_s) for one in chosen]


def _own(pid: int, why: Mapping[str, Any]) -> bool:
    """Whether the caller took the lease or hold of process ``pid`` that was asked for as ``why`` (`provenance.observe`): this process holds
    it, or it was asked under the name or harness session this caller works for (`provenance.identity`: an agent's own commands and the
    tasks it hands work to, in whatever worktree and under whatever program), or, from a caller that says no such thing, from the same
    worktree and branch under the same requester (an agent's `up` and its later `down` are two processes of one session). Another agent's
    lease, from another session or worktree, is not."""
    if pid == os.getpid():
        return True
    if mine := provenance.identity():
        return why.get("requester") == mine
    here = provenance.describe(os.getpid())
    return bool(here.get("worktree")) and (why.get("worktree"), why.get("branch"), why.get("requester")) == (
        here["worktree"], here["branch"], provenance.asked()["requester"])


def _ours(one: _Held) -> set[str]:
    """The leases of the broker on this server that the caller took or that its own tasks hold: an agent's `down` ends them and does not
    count them as somebody else's use."""
    return {str(each["lease"]) for each in one.leases if _own(int(each["pid"]), each)} if caller.marked() else set()


def _free(one: _Held, manager: Any, root: Any, wait_s: float) -> Freed:
    # an agent never signals a holder that still runs and is not its own: that is somebody's running work (`ops.down` holds the same line)
    kept = [hold for hold in one.holds if caller.marked() and hold.alive() and not _own(hold.pid, hold.why or {})]
    letting = [hold for hold in one.holds if hold not in kept]
    left = [f"lease {hold.id} is held by pid {hold.pid} ({hold.why.get('requester') or 'another process'}); an agent's down leaves it"
            for hold in kept]
    released: list[str] = []
    if letting:   # each holder ends, and with it its lease and, when nothing else uses it, the server
        done = holding.down(letting, manager=manager, wait_s=wait_s)
        said = [f"released lease {hold.id}" + (f" on port {hold.port}" if hold.port else "") for hold, _why, _ran_on in done]
        if not one.port or one.port not in {held.port for held in _holding(manager)}:
            why = [f"{line}: {why}" for line, (_hold, why, _ran_on) in zip(said, done, strict=True)]
            return Freed(one.port, (*why, *left), (ops.withdraw(root, one.port),) if one.port and not any(r for *_, r in done) else (),
                         left=bool(kept) or any(ran_on for *_, ran_on in done))
        released = said
    elif not one.port:   # a lease still queued that is somebody's: nothing else of it is on a server
        return Freed(0, tuple(left), left=True)
    try:
        stopped, note = ops.down(one.port, root=root, manager=manager, leaving=_ours(one))
    except ops.Left as no:   # an agent's choice: what it would have cut off is said
        return Freed(one.port, (*released, *left, *no.lines), left=True)
    except ops.Refused as no:
        if len(no.lines) == 1:
            return Freed(one.port, (*released, no.lines[0]), left=True)
        return Freed(one.port, tuple(released), (f"error: {no.lines[0]}", *no.lines[1:]), left=True, failed=True)
    ended = (f"stopped {stopped.base_url} (pid {stopped.pid})" if stopped.was_running
             else f"nothing was running on port {stopped.port}; removed the record")
    return Freed(one.port, (*released, *one.freed(), ended), (note,) if note else ())
