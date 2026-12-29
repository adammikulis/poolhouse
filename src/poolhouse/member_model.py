"""A model another device of the pool serves, used from this computer (``--on DEVICE``).

While it is used this process holds a lease on that device (`fleet.member_leases`), renewed until it lets go, and listens on this computer's own
loopback: each call a program here makes there, with the key kept for that port (`serverkeys`), goes to the device over the pool's member
connection (`fleet.remote.Member`), signed, sealed and pinned to its certificate, to the ``/infer`` routes the app's chat uses. Nothing new is
opened between the devices for it, and the listener here answers only the holder of its key.

The device is looked up by its name once, at the start; from then on the use is pinned to that device's fingerprint and ends when that device
leaves the pool. What it sends is text from outside: names and errors are shown without control characters.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from poolhouse import errors, node_health, serverkeys
from poolhouse.fleet import service_pool, tls
from poolhouse.fleet.infer_proxy import INFER_TIMEOUT, PROXY_CALLS, PROXY_READS
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.http import MOST_BODY, ServerError, ServerUnreachable, json_body
from poolhouse.isolation import wire
from poolhouse.isolation.serving import IDLE_SECONDS, Server
from poolhouse.safetext import escape

__all__ = ["Unavailable", "Used", "find", "used"]

KEPT_HERE = frozenset({"authorization", "x-api-key", "cookie", "proxy-authorization", "host", "content-length", "content-encoding",
                       "transfer-encoding", "accept-encoding", "connection", "keep-alive", "te"})
"""The fields of a program's request that are not passed to the other device: its credential for the listener here, and how it was framed."""
TTL_BOUNDS_S = (1.0, 600.0)
"""The shortest and longest lease another device is believed to give: renewing is every quarter of it."""
SHOWN_MOST = 300
_LEASE = re.compile(r"[0-9a-f]{32}\Z")


class Unavailable(RuntimeError, errors.Error):
    """A model of another device that cannot be used; the message says why."""


@dataclass(frozen=True, slots=True)
class Used:
    """A member's model while it is used: the loopback address it is asked at here, the device that serves it, its name there and that
    device's fingerprint."""

    base_url: str
    device: str
    model: str
    fingerprint: str


def _shown(text: object) -> str:
    """``text``, which another device may have written, fit for a terminal."""
    return escape(str(text), SHOWN_MOST)


def _said(why: BaseException) -> str:
    """``why`` in the words of the device that answered, where one did."""
    return _shown(json_body(str(getattr(why, "body", "") or "").encode()).get("error") or why)


def _members(pool: service_pool.Pool) -> list[dict[str, Any]]:
    """The active members of ``pool``, as its node lists them."""
    status = node_health.call(pool.state, "pool_status")
    return [one for one in status.get("members") or [] if one.get("status") == "active"]


def _name(member: dict[str, Any]) -> str:
    return str(member.get("name") or str(member["fingerprint"])[:12])


def _named(members: list[dict[str, Any]], device: str) -> dict[str, Any]:
    """The one other member ``device`` names: its device fingerprint, or its name when one device has it."""
    if device == "all":
        raise Unavailable("--on names one device")
    by = (lambda one: one["fingerprint"]) if service_pool.HEX64.match(device) else _name
    found = [one for one in members if by(one) == device]
    if len(found) > 1:
        listed = ", ".join(f"{_shown(_name(one))} {one['fingerprint']}{' (this device)' if one.get('self') else ''}" for one in found)
        raise Unavailable(f"two devices of this pool are called {_shown(device)}; name one by its fingerprint: {listed}")
    if not found:
        names = ", ".join(_shown(_name(one)) for one in members if not one.get("self")) or "none"
        raise Unavailable(f"no device of this pool is called {_shown(device)} (devices: {names})")
    if found[0].get("self"):
        raise Unavailable(f"{_shown(device)} is this device: name the model alone, without --on")
    return found[0]


def _reach(pool: service_pool.Pool, identity: tls.Identity | None, fingerprint: str, name: str) -> Member:
    """The client of the compute service of the device ``fingerprint``, called ``name``."""
    rows = [row for row in pool.services() if row.device == fingerprint and row.answers]
    if not rows:
        raise Unavailable(f"{name} takes no calls now: it serves other devices while its Poolhouse daemon runs and listens for them "
                          "(`poolhouse-traind --lan` there)")
    return Member.from_binding(rows[0], pool=pool, identity=identity)


def _served(member: Member, name: str, model: str) -> str:
    """The model ``member`` serves that ``model`` names, or the only one it serves."""
    try:
        report = member.health()
    except (MemberError, PermissionError, OSError, ValueError) as why:
        raise Unavailable(f"{name} does not answer: {_said(why)}") from why
    rows = report.get("serving") if isinstance(report, dict) else None
    served = [names for row in rows or [] if isinstance(row, dict)
              if (names := [one for one in (Path(str(path)).name for path in row.get("models") or []) if one.isprintable()])]
    listed = ", ".join(names[-1] for names in served) or "none"
    if not model:
        if len(served) != 1:
            raise Unavailable(f"{name} serves several models; name one of: {listed}" if served else
                              f"{name} serves no model now; start one there with `poolhouse serve up` or in its app")
        return served[0][-1]
    wanted = Path(model).name.lower()
    found = ([names for names in served if any(one.lower() == wanted for one in names)]
             or [names for names in served if any(wanted in one.lower() for one in names)])
    if len(found) != 1:
        raise Unavailable(f"{name} serves {'several models' if found else 'no model'} called {model!r}; it serves: {listed}")
    return next(one for one in found[0] if wanted in one.lower())


def find(device: str, model: str = "", *, pool: service_pool.Pool | None = None,
         identity: tls.Identity | None = None) -> tuple[Member, str, str]:
    """The member ``device`` names (its name or device fingerprint), that name, and the model it serves that ``model`` names, or the only
    one it serves. ``pool`` and ``identity`` are this device's own unless another node's are given."""
    try:
        pool = pool or service_pool.default()
        picked = _named(_members(pool), device)
        name = _shown(_name(picked))
        member = _reach(pool, identity, picked["fingerprint"], name)
    except (PermissionError, OSError, ValueError, KeyError, tls.TlsUnavailable) as why:
        raise Unavailable(_shown(why)) from why
    return member, name, _served(member, name, model)


class _Use:
    """One member's model while it is used: its lease on that device, renewed from a thread, and why it was lost if it was."""

    def __init__(self, device: str, model: str, say: Callable[[str], None], pool: service_pool.Pool | None,
                 identity: tls.Identity | None) -> None:
        self.say, self.pool, self.identity = say, pool or service_pool.default(), identity
        self.member: Member | None = None
        self.device, self.model, self.lease = device, model, ""   # as asked for, then as the device names them
        self.fingerprint = ""
        self.ttl, self.renewed, self.ended = 0.0, 0.0, ""
        self._ending = threading.Lock()
        self._closing = threading.Event()
        self._renewing: threading.Thread | None = None

    def open(self) -> None:
        """Look the device up, pin its fingerprint and take the lease."""
        member, self.device, self.model = find(self.device, self.model, pool=self.pool, identity=self.identity)
        self.fingerprint = member.beacon.machine
        self._hold(member)

    def _hold(self, member: Member) -> None:
        try:
            got = member.lease_model(self.model)
            lease, ttl = str(got["lease"]), float(got["ttl_s"])
            if not (_LEASE.match(lease) and TTL_BOUNDS_S[0] <= ttl <= TTL_BOUNDS_S[1]):
                raise ValueError(f"it answered with no lease this device takes (ttl_s {got['ttl_s']!r})")
        except (MemberError, PermissionError, OSError, KeyError, TypeError, ValueError, OverflowError) as why:
            raise Unavailable(f"{self.device} would not hold {self.model}: {_said(why)}") from why
        self.member, self.lease, self.ttl, self.renewed = member, lease, ttl, time.monotonic()

    def keep(self) -> None:
        """Renew the lease until `close`."""
        self._renewing = threading.Thread(target=self._renew, name="member-model", daemon=True)
        self._renewing.start()

    def present(self) -> bool:
        """Whether the pinned device is still a member of the pool; the use ends when it is not."""
        try:
            there = any(one["fingerprint"] == self.fingerprint for one in _members(self.pool))
        except (OSError, ValueError, KeyError):
            return True   # the node cannot be asked: each call is refused until it can
        if not there:
            self._lost("it is no longer a device of this pool")
        return there

    def _renew(self) -> None:
        try:
            while not self._closing.wait(self.ttl / 4) and not self.ended:
                self._renewal()
        finally:
            if not self._closing.is_set() and not self.ended:   # whatever stopped this thread, the use does not go on unrenewed
                self._lost("its lease could not be renewed")

    def _renewal(self) -> None:
        if not self.present():
            return
        try:
            got = self.member.renew_lease(self.lease)
            if not isinstance(got, dict) or got.get("lease") != self.lease:
                raise ValueError("it is not a renewal")
            self.renewed = time.monotonic()
            return
        except MemberError as why:
            if why.status == 403:
                self._lost(_said(why))
                return
            if why.status not in (404, 410):   # no answer: given up only once the lease has run out over there
                if time.monotonic() - self.renewed > self.ttl:
                    self._lost(_said(why))
                return
            gone = _said(why)   # that lease is over there no more: its service restarted, or its server stopped
        except (PermissionError, OSError) as why:
            gone = _said(why)   # this device's record of that service changed
        except ValueError as why:
            self._lost(f"the reply to a renewal cannot be read: {_said(why)}")
            return
        try:
            self._hold(_reach(self.pool, self.identity, self.fingerprint, self.device))
        except (Unavailable, PermissionError, OSError):
            if time.monotonic() - self.renewed > self.ttl:   # until then it is tried again: a service that restarts is back within that
                self._lost(gone)

    def _lost(self, why: str) -> None:
        with self._ending:
            if self.ended:
                return
            self.ended = f"lost {self.model} on {self.device}: {why}"
        self.say(self.ended)

    def close(self) -> None:
        self._closing.set()
        if self._renewing is not None:
            self._renewing.join(timeout=IDLE_SECONDS)
        if self.member is not None and self.lease and not self.ended:
            try:
                self.member.end_lease(self.lease)
            except (MemberError, PermissionError, OSError, ValueError) as why:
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
        self.port, self.key = 0, secrets.token_hex(32)   # the key is set before anything is accepted
        self._server = Server(socket.AF_INET, ("127.0.0.1", 0), self._connection)

    def start(self) -> str:
        self.port = int(self._server.start()[1])
        serverkeys.issue(self.port, self.key)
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
        member = use.member
        try:
            with member.inference(target, method=head.method, data=body, headers=passed, timeout=INFER_TIMEOUT) as answer:
                self._relay(sock, head.method, answer, member.check_current)
        except ServerUnreachable as why:
            _refuse(sock, 502, f"{use.device} cannot be reached: {_shown(why)}")
        except ServerError as why:
            _refuse(sock, why.status or 502, f"{use.device}: {_said(why)}")
        except (PermissionError, OSError, HTTPException) as why:
            use.present()
            _refuse(sock, 502, f"the call to {use.device} did not finish: {_shown(why)}")

    def _relay(self, sock: socket.socket, method: str, answer: Any, current: Callable[[], None] = lambda: None) -> None:
        """Pass the member's answer on as it is generated, checking before each block that the device is still the one authorized
        (``current``). Cut off on the way, a stream says so in an error event, and an answer of a stated length is left short, so that
        neither is taken for a whole one."""
        kind = answer.headers.get("Content-Type", "application/json")
        length = answer.headers.get("Content-Length")
        fields = [f"Content-Type: {kind}", *([f"Content-Length: {length}"] if length else []), "Connection: close"]
        head = "\r\n".join([f"HTTP/1.1 {answer.status} {wire.reason(answer.status)}", *fields, "", ""])
        if not wire.send(sock, head.encode("latin-1", "replace")) or method == "HEAD":
            return
        read = getattr(answer, "read1", answer.read)   # read1: a token is passed on when it arrives, not once a block is full
        try:
            while block := read(1 << 16):
                current()
                if not wire.send(sock, block):
                    return   # the program here hung up: closing the call is what stops the other device's generation
        except (PermissionError, OSError, HTTPException) as why:   # the status line has gone, so no second answer can follow it
            if isinstance(why, PermissionError):
                self.use.present()
            if kind.startswith("text/event-stream"):
                said = _error(f"{self.use.device} stopped answering part way: {_shown(why)}")
                wire.send(sock, b"\n\nevent: error\ndata: " + said + b"\n\n")


@contextlib.contextmanager
def used(device: str, model: str = "", *, say: Callable[[str], None], pool: service_pool.Pool | None = None,
         identity: tls.Identity | None = None) -> Iterator[Used]:
    """The model ``device`` serves (`find`), used from here for the block: held on that device, and asked at the loopback address yielded.
    ``say`` is told what this means as it starts, and when it is lost before the block ends."""
    use = _Use(device, model, say, pool, identity)
    use.open()
    listener = _Listener(use)
    try:
        url = listener.start()
        say(f"Your prompts and files go to {use.device}, and its replies decide what this session does.")
        use.keep()
        yield Used(url, use.device, use.model, use.fingerprint)
    finally:
        with contextlib.suppress(OSError, RuntimeError):
            listener.stop()
        use.close()
