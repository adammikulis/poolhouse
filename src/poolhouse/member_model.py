"""A model another device of the pool serves, used from this computer (``--on DEVICE``).

While it is used this process holds a lease on that device (`fleet.member_leases`), renewed until it lets go, and listens on this computer's own
loopback: each call a program here makes there, with the key kept for that port (`serverkeys`), goes to the device over the pool's member
connection (`fleet.remote.Member`), signed, sealed and pinned to its certificate, to the ``/infer`` routes the app's chat uses. Nothing new is
opened between the devices for it, and the listener here answers only the holder of its key.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from poolhouse import errors, serverkeys
from poolhouse.fleet import service_pool, tls
from poolhouse.fleet.infer_proxy import INFER_TIMEOUT, PROXY_CALLS, PROXY_READS
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.http import MOST_BODY, ServerError, ServerUnreachable, json_body
from poolhouse.isolation import wire
from poolhouse.isolation.serving import IDLE_SECONDS, Server
from poolhouse.testfarm.client import ShardError, choose

__all__ = ["Unavailable", "Used", "find", "used"]

KEPT_HERE = frozenset({"authorization", "x-api-key", "cookie", "proxy-authorization", "host", "content-length", "content-encoding",
                       "transfer-encoding", "accept-encoding", "connection", "keep-alive", "te"})
"""The fields of a program's request that are not passed to the other device: its credential for the listener here, and how it was framed."""


class Unavailable(RuntimeError, errors.Error):
    """A model of another device that cannot be used; the message says why."""


@dataclass(frozen=True, slots=True)
class Used:
    """A member's model while it is used: the loopback address it is asked at here, the device that serves it and its name there."""

    base_url: str
    device: str
    model: str


def _said(why: BaseException) -> str:
    """``why`` in the words of the device that answered, where one did."""
    said = json_body(str(getattr(why, "body", "") or "").encode()).get("error")
    return str(said) if said else str(why)


def find(device: str, model: str = "", *, pool: service_pool.Pool | None = None,
         identity: tls.Identity | None = None) -> tuple[Member, str, str]:
    """The member ``device`` names (its name or device fingerprint), that name, and the model it serves that ``model`` names, or the only
    one it serves. ``pool`` and ``identity`` are this device's own unless another node's are given."""
    try:
        pool = pool or service_pool.default()
        own = (identity or tls.local()).fingerprint
        rows = pool.services()
        if any(row.fingerprint == own and device in (row.name, row.device) for row in rows):
            raise Unavailable(f"{device} is this device: name the model alone, without --on")
        [picked] = choose(device, [{"name": row.name, "fingerprint": row.device, "row": row} for row in rows if row.fingerprint != own])[:1]
        member = Member.from_binding(picked["row"], pool=pool, identity=identity)
    except (PermissionError, OSError, ShardError, tls.TlsUnavailable) as why:
        raise Unavailable(str(why)) from why
    name = picked["name"]
    try:
        report = member.health()
    except (MemberError, PermissionError, OSError) as why:
        raise Unavailable(f"{name} does not answer: {_said(why)}") from why
    served = [[Path(str(one)).name for one in row.get("models") or []] for row in report.get("serving") or [] if row.get("models")]
    listed = ", ".join(names[-1] for names in served) or "none"
    if not model:
        if len(served) != 1:
            raise Unavailable(f"{name} serves several models; name one of: {listed}" if served else
                              f"{name} serves no model now; start one there with `poolhouse serve up` or in its app")
        return member, name, served[0][-1]
    wanted = Path(model).name.lower()
    found = ([names for names in served if any(one.lower() == wanted for one in names)]
             or [names for names in served if any(wanted in one.lower() for one in names)])
    if len(found) != 1:
        raise Unavailable(f"{name} serves {'several models' if found else 'no model'} called {model!r}; it serves: {listed}")
    return member, name, next(one for one in found[0] if wanted in one.lower())


class _Use:
    """One member's model while it is used: its lease on that device, renewed from a thread, and why it was lost if it was."""

    def __init__(self, device: str, model: str, say: Callable[[str], None], pool: service_pool.Pool | None,
                 identity: tls.Identity | None) -> None:
        self.say, self.pool, self.identity = say, pool, identity
        self.member: Member | None = None
        self.device, self.model, self.lease = device, model, ""   # as asked for, then as the device names them
        self.ttl, self.renewed, self.ended = 0.0, 0.0, ""
        self._closing = threading.Event()
        self._renewing: threading.Thread | None = None

    def open(self) -> None:
        """Take the lease; called again for the same model when the one it had is gone."""
        member, device, model = find(self.device, self.model, pool=self.pool, identity=self.identity)
        try:
            got = member.lease_model(model)
            self.member, self.device, self.model = member, device, model
            self.lease, self.ttl, self.renewed = str(got["lease"]), float(got["ttl_s"]), time.monotonic()
        except (MemberError, PermissionError, OSError, KeyError, ValueError) as why:
            raise Unavailable(f"{device} would not hold {model}: {_said(why)}") from why

    def keep(self) -> None:
        """Renew the lease until `close`."""
        self._renewing = threading.Thread(target=self._renew, name="member-model", daemon=True)
        self._renewing.start()

    def _renew(self) -> None:
        while not self._closing.wait(self.ttl / 4):
            try:
                self.member.renew_lease(self.lease)
                self.renewed = time.monotonic()
                continue
            except MemberError as why:
                if why.status == 403:
                    return self._lost(_said(why))
                if why.status not in (404, 410):   # no answer: given up only once the lease has run out over there
                    if time.monotonic() - self.renewed > self.ttl:
                        return self._lost(_said(why))
                    continue
                gone = _said(why)   # that lease is over there no more: its service restarted, or its server stopped
            except (PermissionError, OSError) as why:
                gone = str(why)   # this device's record of that service changed
            try:
                self.open()
            except Unavailable:
                if time.monotonic() - self.renewed > self.ttl:   # until then it is tried again: a service that restarts is back within that
                    return self._lost(gone)

    def _lost(self, why: str) -> None:
        self.ended = f"lost {self.model} on {self.device}: {why}"
        self.say(self.ended)

    def close(self) -> None:
        self._closing.set()
        if self._renewing is not None:
            self._renewing.join(timeout=IDLE_SECONDS)
        if self.member is not None and self.lease and not self.ended:
            try:
                self.member.end_lease(self.lease)
            except (MemberError, PermissionError, OSError) as why:
                self.say(f"{self.device} was not told that {self.model} is no longer used; it lets go by itself in {self.ttl:g}s: {_said(why)}")


def _error(message: str) -> bytes:
    """An error in the shape both of the APIs a harness speaks read."""
    return json.dumps({"type": "error", "error": {"type": "api_error", "message": message}}).encode()


def _refuse(sock: socket.socket, status: int, message: str) -> None:
    wire.answer(sock, status, _error(message))


class _Listener:
    """The loopback listener on this computer that carries a program's calls to the member's model."""

    def __init__(self, use: _Use) -> None:
        self.use = use
        self.port, self.key = 0, ""
        self._server = Server(socket.AF_INET, ("127.0.0.1", 0), self._connection)

    def start(self) -> str:
        self.port = int(self._server.start()[1])
        self.key = serverkeys.issue(self.port)
        serverkeys.bind(self.port, os.getpid())
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        self._server.stop()
        if self.port:
            serverkeys.bind(self.port, 0)   # the listener is gone while this process lives on: its key goes with it
            serverkeys.forget(self.port)

    def _connection(self, sock: socket.socket) -> None:
        sock.settimeout(IDLE_SECONDS)
        buffer = bytearray()
        try:
            head = wire.read_head(sock, buffer)
            wire.origin_form(head.target)
            self._authenticate(head)
            post = head.method == "POST"
            if head.method not in ("GET", "HEAD", "POST") or not (PROXY_CALLS if post else PROXY_READS).fullmatch(head.target):
                raise wire.Refusal(404, "that is not a path a model is asked on")
            if post and head.one("content-length") is None:
                raise wire.Refusal(411, "a request states the length of its body")
            body = wire.read_body(sock, buffer, wire.length_of(head, MOST_BODY)) if post else None
        except wire.Refusal as why:
            _refuse(sock, why.status, why.why)
            return
        self._carry(sock, head, body)

    def _authenticate(self, head: wire.Head) -> None:
        given = [] if (api := head.one("x-api-key")) is None else [api.strip()]
        if (auth := head.one("authorization")) is not None:
            scheme, _, value = auth.strip().partition(" ")
            given.append(value.strip() if scheme.lower() == "bearer" else "")
        if not given or not all(hmac.compare_digest(each.encode(), self.key.encode()) for each in given):
            raise wire.Refusal(401, "this listener answers the holder of its key")

    def _carry(self, sock: socket.socket, head: wire.Head, body: bytes | None) -> None:
        use = self.use
        if use.ended:
            _refuse(sock, 503, use.ended)
            return
        path, _, query = head.target.partition("?")
        asked = [(name, value) for name, value in urllib.parse.parse_qsl(query, keep_blank_values=True) if name != "poolhouse_model"]
        target = f"{path}?{urllib.parse.urlencode([*asked, ('poolhouse_model', use.model)])}"
        passed = {name: value for name, value in head.fields if name not in KEPT_HERE and not name.startswith("x-poolhouse")}
        if body is not None:
            passed.setdefault("content-type", "application/json")
        try:
            with use.member.inference(target, method=head.method, data=body, headers=passed, timeout=INFER_TIMEOUT) as answer:
                self._relay(sock, head.method, answer)
        except ServerUnreachable as why:
            _refuse(sock, 502, f"{use.device} cannot be reached: {why}")
        except ServerError as why:
            _refuse(sock, why.status or 502, f"{use.device}: {_said(why)}")
        except (PermissionError, OSError, HTTPException) as why:
            _refuse(sock, 502, f"the call to {use.device} did not finish: {why}")

    def _relay(self, sock: socket.socket, method: str, answer: Any) -> None:
        """Pass the member's answer on as it is generated. Cut off on the way, a stream says so in an error event, and an answer of a stated
        length is left short, so that neither is taken for a whole one."""
        kind = answer.headers.get("Content-Type", "application/json")
        length = answer.headers.get("Content-Length")
        fields = [f"Content-Type: {kind}", *([f"Content-Length: {length}"] if length else []), "Connection: close"]
        head = "\r\n".join([f"HTTP/1.1 {answer.status} {wire.reason(answer.status)}", *fields, "", ""])
        if not wire.send(sock, head.encode("latin-1", "replace")) or method == "HEAD":
            return
        read = getattr(answer, "read1", answer.read)   # read1: a token is passed on when it arrives, not once a block is full
        try:
            while block := read(1 << 16):
                if not wire.send(sock, block):
                    return   # the program here hung up: closing the call is what stops the other device's generation
        except (OSError, HTTPException) as why:   # the status line has gone, so no second answer can follow it
            if kind.startswith("text/event-stream"):
                said = _error(f"{self.use.device} stopped answering part way: {why}")
                wire.send(sock, b"\n\nevent: error\ndata: " + said + b"\n\n")


@contextlib.contextmanager
def used(device: str, model: str = "", *, say: Callable[[str], None], pool: service_pool.Pool | None = None,
         identity: tls.Identity | None = None) -> Iterator[Used]:
    """The model ``device`` serves (`find`), used from here for the block: held on that device, and asked at the loopback address yielded.
    ``say`` is told when it is lost before the block ends."""
    use = _Use(device, model, say, pool, identity)
    use.open()
    listener = _Listener(use)
    try:
        url = listener.start()
        use.keep()
        yield Used(url, use.device, use.model)
    finally:
        with contextlib.suppress(OSError, RuntimeError):
            listener.stop()
        use.close()
