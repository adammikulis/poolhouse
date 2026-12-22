"""Freeing the graphics card: the one release behind ``poolhouse serve down`` and the app's Stop buttons.

A model server of this machine is held by leases: a hold of ``poolhouse serve up`` (its holder process asks the broker), or a lease a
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
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from poolhouse import caller, procscan
from poolhouse.client import is_healthy
from poolhouse.command import Refused
from poolhouse.fleet.serving import withdraw
from poolhouse.ownership import lease_file, recorded_servers, same_process
from poolhouse.serve import admission, broker_wire, holding, inuse, provenance, stopping
from poolhouse.serve.broker import Broker, BrokerError
from poolhouse.serve.leases import orphaned
from poolhouse.serve.manager import ServerManager, manager_for
from poolhouse.serve.matching import model_matches
from poolhouse.serve.ports import PROBE_TIMEOUT, base_url_for, server_pids_on_port

__all__ = ["Freed", "Left", "Stopped", "down", "free", "orphans"]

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


class Left(Refused):
    """A server `down` leaves running by rule, not by failure: an agent never takes one from under a holder or a request that is still
    going, and poolhouse never stops one it did not start."""


@dataclass(frozen=True, slots=True)
class Stopped:
    """A server released: its port, the pid, whether that pid was running before it was stopped and whether it still is."""

    port: int
    base_url: str
    pid: int | None
    was_running: bool
    owner_pid: int | None = None
    still_running: bool = False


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
            + ("" if procscan.alive(pid) else ", whose process had ended"))


def free(target: str = "", *, root: Any = None, manager: Any = None, wait_s: float = 30.0) -> list[Freed]:
    """Free the servers ``target`` names: a lease id (``poolhouse serve leases`` shows its first eight characters), a port, or part of a
    model name; nothing named is every server of this machine. One `Freed` per server, none when nothing is held for ``target``.
    ``wait_s`` bounds the wait for each `up` holder to end once it is signalled (the server's own stop waits `stopping.END_WAIT_S`)."""
    word = (target or "").strip()
    manager = manager or manager_for()
    chosen = [one for one in _holding(manager) if one.named(word)]
    if not chosen and _is_port(word):
        chosen = [_Held(int(word), "")]   # `down` says what is, or is not, on that port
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
    # an agent never signals a holder that still runs and is not its own: that is somebody's running work (`down` holds the same line)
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
            return Freed(one.port, (*why, *left), (withdraw(root, one.port),) if one.port and not any(r for *_, r in done) else (),
                         left=bool(kept) or any(ran_on for *_, ran_on in done))
        released = said
    elif not one.port:   # a lease still queued that is somebody's: nothing else of it is on a server
        return Freed(0, tuple(left), left=True)
    try:
        stopped, note = down(one.port, root=root, manager=manager, leaving=_ours(one))
    except Left as no:   # an agent's choice: what it would have cut off is said
        return Freed(one.port, (*released, *left, *no.lines), left=True)
    except Refused as no:
        if len(no.lines) == 1:
            return Freed(one.port, (*released, no.lines[0]), left=True)
        return Freed(one.port, tuple(released), (f"error: {no.lines[0]}", *no.lines[1:]), left=True, failed=True)
    ended = (f"stopped {stopped.base_url} (pid {stopped.pid})" if stopped.was_running
             else f"nothing was running on port {stopped.port}; removed the record")
    return Freed(one.port, (*released, *one.freed(), ended), (note,) if note else ())


def down(port: int, *, root: str | Path | None = None, manager: ServerManager | None = None,
         leaving: Collection[str] = ()) -> tuple[Stopped, str]:
    """Stop the server this machine recorded on ``port``, remove its record and withdraw it from the fleet. `Refused`, with
    the broker's answer where it gave one, when the broker will not stop it or its process runs on. A recorded pid that is no
    longer that server is not signalled: only the record is removed. ``manager`` is the one whose records and broker hold the server
    when this process started it through its own broker (the app does); the machine's records and broker otherwise. ``leaving`` are
    the leases of the caller's own that this stop ends, which an agent's stop does not count as somebody else's use."""
    state_file = manager.state_file if manager is not None else lease_file()
    entry = recorded_servers(state_file).get(port)
    url = base_url_for(port)

    if entry is None:
        if not is_healthy(url, timeout=PROBE_TIMEOUT):
            raise Refused(f"nothing is serving on port {port}.")
        held = server_pids_on_port(port)
        where = f" (pid {held[0]})" if held else ""
        raise Refused(f"something is serving on {url}{where}, and this machine has no "
                      "record of starting it.", "  stop it the way it was started.")

    if entry.get("unmanaged"):
        raise Left(f"{url} was adopted and not started by poolhouse, so poolhouse does not "
                   "stop it.", "  stop it the way it was started.")
    owner = entry.get("owner_pid") if isinstance(entry.get("owner_pid"), int) else None
    pid = entry.get("pid") if isinstance(entry.get("pid"), int) else None
    # the broker that holds the lease: the machine's, over its socket; or this process's own, which it started the server through
    own = manager.broker if manager is not None else None
    holder = (broker_wire if owner is not None and owner == broker_wire.running()
              else own if isinstance(own, Broker) and port in own.servers else None)
    # a person's `down` stops the server; an agent's never takes one from under whoever holds it. The broker that owns the record is
    # not a user of the server it manages: only a lease somebody else holds is.
    if caller.marked() and (used := inuse.why_in_use(port, entry, state_file, inuse.Asking(asker=owner if holder is not None else 0,
                                                                                          leaving=leaving))):
        raise Left(f"{url} is left running: {used}.", "  it stops once they let go.")
    if pid is None and admission.live(entry):
        raise Refused(f"{url} is still starting; it has no server process to end yet.", "  run this again once it is up.")
    if holder is None and owner is not None and owner != pid and procscan.alive(owner):
        raise Refused(f"{url} is held by process {owner}, which is still running.",
                      "  that process started it and will stop it.")

    ours = same_process(entry)   # asked before the stop: whether the recorded pid is still the server the record was written for
    answer = holder.stop(port, force=True) if holder is not None else {"unknown": True}
    if answer.get("unknown"):   # no broker holds it: one over the records ends only a process the record proves to be that server
        answer = broker_wire.records_broker(ServerManager(state_file=state_file)).stop(port, force=True)
    refused = "" if answer["stopped"] or answer.get("unknown") else str(answer.get("why"))
    if ours and (procscan.alive(pid) if refused else stopping.runs_on(entry)):
        raise Refused(f"{url} is still running (pid {pid}): {refused or 'it did not end when it was stopped'}.",
                      "  its record is kept; run this again once it can be stopped.")
    if refused:
        raise Refused(f"{url} was not stopped: {refused}.",
                      f"  the server its record was written for (pid {pid}) is not running; the record is kept.")
    kept = _drop_record(port, pid, holder, state_file)
    return Stopped(port, url, pid, ours, owner), "\n".join(filter(None, (kept, withdraw(root, port))))


def _drop_record(port: int, pid: int | None, holder: Any, state_file: Path) -> str:
    """Remove the record of a server that has ended, the copy of the broker that held it (``holder``) first so that it is not written
    back; what to say when that copy could not be dropped."""
    said = ""
    if holder is not None:
        try:
            holder.forget(port, pid)
        except (BrokerError, OSError) as why:
            said = f"  the broker did not drop its copy of the record: {why}"
    ServerManager(state_file=state_file).drop_record(port, pid)
    return said


def orphans(*, root: str | Path | None = None) -> list[tuple[Stopped, str]]:
    """Stop every recorded server whose leasing process has gone, saying which still run; leave every other."""
    state_file = lease_file()
    found = [(port, entry) for port, entry in sorted(recorded_servers(state_file).items())
             if orphaned(entry) and not inuse.why_in_use(port, entry, state_file)]
    broker = broker_wire.records_broker(ServerManager(state_file=state_file))
    out = []
    for port, entry in found:
        pid = int(entry["pid"])
        broker.stop(port, "the process that started it has gone")
        left = stopping.runs_on(entry) is not None
        owner = entry.get("owner_pid") if isinstance(entry.get("owner_pid"), int) else None
        out.append((Stopped(port, base_url_for(port), pid, True, owner, left), "" if left else withdraw(root, port)))
    return out
