"""The leases this device holds for members that use its model servers (the ``/leases`` routes of the daemon).

A member that uses a model here for a while asks this daemon to hold it: the daemon takes a lease in this device's broker on the server that
is already running, and lets it go when the member ends it, stops renewing it or leaves the pool. It starts no server and stops none that
anyone else holds; while the lease lasts the model is not unloaded to make room for another.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from poolhouse import procscan
from poolhouse.log import warn
from poolhouse.ownership import recorded_servers
from poolhouse.serve import ServerInfo, ServerManager, ServerSpec

__all__ = ["REAP_S", "TTL_S", "MemberLeases", "Refused", "answer"]

TTL_S = 60.0
"""How long a lease lasts after it was taken or renewed; the member renews it every quarter of that."""
REAP_S = 5.0
"""How often leases nobody renewed, and those of devices no longer in the pool, are let go."""
TAKE_TIMEOUT_S = 10.0
"""How long taking a server waits for a job that holds this device's GPU before the member is told."""
MOST = 64
"""The most leases held at once, and `MOST_PER_MEMBER` of them for one member."""
MOST_PER_MEMBER = 16
REMEMBERED = 128
"""How many ended leases are remembered, so that a member renewing one is told why it ended."""
STOPPED = "the model server this lease held has stopped"
ROUTE = re.compile(r"/leases/([0-9a-f]{32})/(renew|end)")


class Refused(Exception):
    """A lease that is not given or not found: the HTTP status and what to tell the device that asked."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


@dataclass(slots=True)
class _Held:
    member: str
    """The fingerprint of the member it is held for, "" for this daemon's owner."""
    who: str
    model: str
    info: ServerInfo
    manager: ServerManager
    still_member: Callable[[], object]
    expires: float


def _spec(record: dict, port: int) -> ServerSpec:
    """The running server on ``port`` as its own record says it runs, for a lease that takes it as it is and starts none."""
    kept = {name: record[name] for name in ("cache_type_k", "cache_type_v", "spec_type", "draft", "chat_template_file", "engine")
            if record.get(name)}
    return ServerSpec(model=str(record.get("model") or ""), port=port, context=int(record.get("context") or 0),
                      parallel=max(1, int(record.get("parallel") or 1)), embedding=bool(record.get("embedding")), **kept)


class MemberLeases:
    """The leases held for members by the daemon that hosts ``hosting`` (a `fleet.serving.Hosting`)."""

    def __init__(self, hosting: Any, *, ttl_s: float = TTL_S, reap_s: float = REAP_S) -> None:
        self.hosting = hosting
        self.ttl_s, self.reap_s = ttl_s, reap_s
        self._held: dict[str, _Held] = {}
        self._ended: dict[str, tuple[str, str]] = {}   # lease -> (member, why), the newest `REMEMBERED`
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._reaper: threading.Thread | None = None

    def open(self, member: str, who: str, model: str, still_member: Callable[[], object]) -> dict[str, Any]:
        """Take a lease on the running server of ``model`` for ``member`` (its name is ``who``). ``still_member`` raises
        `PermissionError` once the member has left the pool."""
        port = self.hosting.serving.port_for(model)
        if port is None:
            raise Refused(404, f"no model server here holds {model!r}" if model else "no model server is running on this device")
        with self._lock:
            if len(self._held) >= MOST or sum(one.member == member for one in self._held.values()) >= MOST_PER_MEMBER:
                raise Refused(429, "this device holds as many leases as it takes at once")
        manager = self.hosting.manager or ServerManager()
        record = recorded_servers(manager.state_file).get(port)
        if record and record.get("engine"):
            manager = ServerManager()   # an engine's server is not held by the llama.cpp manager (`Hosting.start`)
        if record is None:
            raise Refused(409, f"the server on port {port} is not one this device's broker runs, so it cannot be held")
        try:
            info = manager.broker.take(_spec(record, port), roam=False, adopt_only=True, timeout=TAKE_TIMEOUT_S,
                                       reason=f"a lease for the member {who}" if member else "a lease of this device's own")
        except (OSError, RuntimeError, ValueError) as why:
            raise Refused(409, f"this device could not hold the model server: {why}") from why
        lease = secrets.token_hex(16)
        with self._lock:
            self._held[lease] = _Held(member, who, model, info, manager, still_member, time.monotonic() + self.ttl_s)
            if self._reaper is None:
                self._reaper = threading.Thread(target=self._reaping, name="member-leases", daemon=True)
                self._reaper.start()
        return {"lease": lease, "model": model, "port": port, "ttl_s": self.ttl_s}

    def renew(self, member: str, lease: str) -> dict[str, Any]:
        held = self._owned(member, lease)
        if not procscan.alive(held.info.pid):
            self._drop(lease, STOPPED)
            raise Refused(410, STOPPED)
        with self._lock:
            held.expires = time.monotonic() + self.ttl_s
        return {"lease": lease, "ttl_s": self.ttl_s}

    def end(self, member: str, lease: str) -> None:
        self._owned(member, lease)
        self._drop(lease, "it was let go by the device that held it")

    def listed(self, member: str) -> list[dict[str, Any]]:
        """The leases ``member`` holds here, or all of them for the owner ("")."""
        with self._lock:
            return [{"lease": lease, "member": held.who, "model": held.model, "port": held.info.port}
                    for lease, held in self._held.items() if not member or held.member == member]

    def reap(self) -> None:
        """Let go of every lease that was not renewed, whose server stopped, or whose member has left the pool."""
        now = time.monotonic()
        with self._lock:
            rows = list(self._held.items())
        for lease, held in rows:
            if held.expires < now:
                self._drop(lease, f"the lease was not renewed for {self.ttl_s:g}s")
            elif not procscan.alive(held.info.pid):
                self._drop(lease, STOPPED)
            else:
                try:
                    held.still_member()
                except PermissionError:
                    self._drop(lease, "this device is not a member of the pool")

    def close(self) -> None:
        """Let go of every lease, as this daemon ends."""
        self._closing.set()
        with self._lock:
            held = list(self._held)
        for lease in held:
            self._drop(lease, "this device's compute service is ending")

    def _reaping(self) -> None:
        while not self._closing.wait(self.reap_s):
            self.reap()
            with self._lock:
                if not self._held:
                    self._reaper = None
                    return

    def _owned(self, member: str, lease: str) -> _Held:
        with self._lock:
            held, ended = self._held.get(lease), self._ended.get(lease)
        if held is not None and (not member or held.member == member):
            return held
        if ended is not None and (not member or ended[0] == member):
            raise Refused(410, ended[1])
        raise Refused(404, "this device holds no such lease")

    def _drop(self, lease: str, why: str) -> None:
        with self._lock:
            held = self._held.pop(lease, None)
            if held is None:
                return
            self._ended[lease] = (held.member, why)
            while len(self._ended) > REMEMBERED:
                del self._ended[next(iter(self._ended))]
        try:
            held.manager.broker.drop(held.info)
        except (OSError, RuntimeError, ValueError) as error:
            warn(f"  the lease on port {held.info.port} for {held.who} was not let go: {error}")


def answer(handler: Any, leases: MemberLeases, path: str, body: bytes) -> None:
    """The ``/leases`` routes, on a request the daemon has already authenticated: ``GET`` lists, ``POST`` opens a lease,
    ``POST <lease>/renew`` keeps it and ``<lease>/end`` lets it go. A member sees and changes only its own."""
    member, pool = handler._requester(), handler._roster
    still = (lambda: pool.authorize(member)) if member else (lambda: None)
    try:
        if path == "/leases" and handler.command == "GET":
            handler._send(200, {"leases": leases.listed(member)})
        elif path == "/leases":
            model = handler._object(body).get("model")
            if not isinstance(model, str) or not model:
                raise Refused(400, "name the model to hold")
            who = pool.authorize(member).name if member else "this device"
            handler._send(201, leases.open(member, "".join(one for one in who if one.isprintable())[:64], model, still))
        elif (found := ROUTE.fullmatch(path)) and handler.command == "POST":
            lease, verb = found.groups()
            if verb == "renew":
                handler._send(200, leases.renew(member, lease))
            else:
                leases.end(member, lease)
                handler._send(200, {"lease": lease})
        else:
            handler._send(404, {"error": "no such route"})
    except Refused as why:
        handler._send(why.status, {"error": why.message})
    except PermissionError as why:
        handler._send(403, {"error": str(why)})
