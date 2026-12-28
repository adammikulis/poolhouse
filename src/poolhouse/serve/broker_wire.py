"""The broker behind a loopback socket, and the calls that reach it.

One JSON object per line each way. `serve` runs the machine's one broker -- it holds
``broker.lock`` -- and writes its port and token to ``broker.json``, readable by this user
alone. Every client call finds the broker there and starts one when none answers, so no
caller starts it by hand.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import math
import os
import re
import secrets
import select
import socket
import socketserver
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from poolhouse import home, jobs, maintenance, optional, procscan, runtime_age, spawned
from poolhouse.files import read_json, write_json
from poolhouse.lock import Busy, only_one
from poolhouse.log import say as say_out
from poolhouse.ownership import lease_file
from poolhouse.platform import on_quit, private_file
from poolhouse.serve import broker_runtime, guarded, provenance
from poolhouse.serve.backend import LlamaServerBackend, ServerFailed, ServerInfo, ServerSpec
from poolhouse.serve.broker import IDLE_S, Ask, Broker, BrokerError, Grant, who
from poolhouse.serve.broker_leasing import Leasing
from poolhouse.serve.broker_lifecycle import retire
from poolhouse.serve.decision_process import MAX_FRAME
from poolhouse.serve.decision_residents import DecisionOwner, validate_record, validate_result
from poolhouse.serve.events import Caller, Growth
from poolhouse.serve.manager import ServerManager
from poolhouse.serve.ports import DEFAULT_HOST
from poolhouse.serve.process import owns_connection

__all__ = ["call", "claim", "cores", "give_back_cores", "lease", "record_path", "release",
           "serve", "startup", "status", "stop", "unclaim"]

LOCAL_ENV = "POOLHOUSE_BROKER_LOCAL"
"""Set to ``1`` to run the broker inside the process instead of reaching the machine's."""

START_WAIT_S = 30.0
REAP_EVERY_S = 1.0
ADOPT_EVERY_S = 30.0
QUIET_S = 900.0


def record_path() -> Path:
    """Where the running broker writes its pid, port and token."""
    return home.state("broker.json")


def failure_path() -> Path:
    """Where a broker that could not start leaves why, for the client that started it."""
    return home.state("broker.failure.json")


def log_path() -> Path:
    """Where a broker a client started writes its output."""
    return home.cache("logs", "broker.log")


class _Handler(socketserver.StreamRequestHandler):
    server: _Server

    def handle(self) -> None:
        body = {}
        try:
            raw = self.rfile.readline(MAX_FRAME + 1)
            if len(raw) > MAX_FRAME:
                raise ValueError("The broker request exceeds its fixed size limit.")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("A broker request must be an object.")
            reply = self.server.answer(body, connected=lambda: _connected(self.connection, int(body.get("pid") or 0)))
        except (BrokerError, ServerFailed, ValueError, TypeError, KeyError, OSError,
                RuntimeError) as exc:
            reply = {"ok": False, "error": str(exc), "kind": type(exc).__name__}
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            decision = isinstance(body, dict) and body.get("op") == "decision" and self.server.owned is not None
            if decision:
                reply.update(request_id=body.get("request_id"), broker_instance=self.server.owned.instance)
            self.wfile.write((json.dumps(reply) + "\n").encode("utf-8"))
            self.wfile.flush()
            if decision:
                # Keep the accepted descriptor owned until the client verifies the
                # result's process and instance. Losing this ACK never repeats work.
                self.connection.settimeout(5)
                with contextlib.suppress(OSError, ValueError):
                    acknowledgement = self.rfile.readline(257)
                    if len(acknowledgement) > 256 or json.loads(acknowledgement) != {
                            "ack": body.get("request_id"), "broker_instance": self.server.owned.instance}:
                        return


def _connected(connection: socket.socket, pid: int) -> bool:
    try:
        return (not select.select([connection], [], [], 0)[0]
                and owns_connection(pid, connection.getpeername(), connection.getsockname()))
    except (OSError, ValueError):
        return False


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, broker: Broker, *, owned=None) -> None:
        super().__init__((DEFAULT_HOST, 0), _Handler)
        self.broker = broker
        self.closing = threading.Event()
        self.runtime = broker_runtime.snapshot()
        self.token = secrets.token_hex(16)
        self.owned = owned

    def shutdown(self) -> None:
        self._cancel_waiters()
        super().shutdown()

    def server_close(self) -> None:
        self._cancel_waiters()
        self.broker.close_decisions()
        super().server_close()

    def _cancel_waiters(self) -> None:
        self.closing.set()
        with self.broker._cond:
            self.broker._cond.notify_all()

    def retiring(self, *, carrying: bool) -> bool:
        """Seal the broker and stop serving when it has no work (`broker_lifecycle.retire`); whether it did."""
        if not retire(self.broker, carrying=carrying):
            return False
        self.closing.set()
        threading.Thread(target=self.shutdown, daemon=True).start()
        return True

    def answer(self, body: dict[str, Any], *, connected: Any = None) -> dict[str, Any]:
        if body.get("token") != self.token:
            return {"ok": False, "error": "wrong broker token"}
        op, pid = body.get("op"), int(body.get("pid") or 0)
        wire_options(body.get("options"))
        if op == "ping":
            return {"ok": True, "pid": os.getpid(), "runtime": self.runtime}
        if op == "idle-retire":
            if connected is None or not connected():
                raise PermissionError("Only a connected process may request idle broker retirement.")
            # a broker older than the selected runtime hands over with its servers (``carrying``); any other keeps them
            return {"ok": True, "retiring": self.retiring(carrying=bool(body.get("carrying")) and runtime_age.is_older())}
        if self.closing.is_set() and op != "status":
            raise RuntimeError("The broker is retiring; reconnect to its replacement.")
        if op == "decision":
            if (self.owned is None or connected is None or not connected()
                    or type(body.get("pid")) is not int or pid <= 0):
                raise PermissionError("Resident decisions require an owned broker and a connected worker.")
            if set(body) != {"op", "token", "pid", "permit_id", "request_id", "model_digest", "record", "broker_instance"}:
                raise ValueError("A resident request contains only its permit and bounded record.")
            if body["broker_instance"] != self.owned.instance:
                raise PermissionError("The resident request names another broker generation.")
            validate_record(body["record"])
            started = procscan.started_at(pid)
            if started is None:
                raise PermissionError("The decision worker cannot prove its current process generation.")
            request = {key: body[key] for key in ("permit_id", "request_id", "model_digest", "record")}
            authorization = optional.module("poolhouse.serve.decision_authority").DecisionAuthorization(
                self.owned, request, {"pid": pid, "started": started})
            owner = DecisionOwner("permit:" + body["permit_id"], pid, started)
            result = self.broker.decision_once(body["record"], body["request_id"], owner, authorization,
                                             lambda: not self.closing.is_set() and connected())
            return {"ok": True, "result": result}
        if op == "lease":
            ask = Ask.from_json(body)
            return {"ok": True, **self.broker.lease(ask, timeout=float(body["wait_s"])).as_dict()}
        if op == "start":
            info = self.broker.start(
                spec_from(body["spec"]),
                Caller(pid=pid, label=str(body.get("label") or ""), claim=body.get("claim") or {}),
                timeout=body.get("timeout_s"), options=body.get("options") or {})
            return {"ok": True, **info_dict(info)}
        if op == "drop":
            self.broker.drop(ServerInfo(**{**info_fields(body["info"]), "process": None}),
                             grace_s=float(body.get("grace_s") or 5.0))
            return {"ok": True}
        if op == "escalate":
            info = self.broker.escalate(
                spec_from(body["spec"]),
                Growth(int(body.get("add_slots") or 1), body.get("room"), body.get("timeout_s"),
                       bool(body.get("anyway"))),
                Caller(pid=pid), options=body.get("options") or {})
            return {"ok": True, **info_dict(info)}
        if op == "detach":
            self.broker.detach(ServerInfo(**info_fields(body["info"])))
            return {"ok": True}
        if op == "release":
            return {"ok": True, "released": self.broker.release(str(body["lease"]))}
        if op == "startup":
            return {"ok": True, "receipt": self.broker.startup(int(body["port"]))}
        if op == "status":
            return {"ok": True, **self.broker.snapshot(), "runtime": self.runtime}
        if op == "stop":
            return {"ok": True, **self.broker.stop(int(body["port"]), str(body.get("why") or ""), force=bool(body.get("force")))}
        if op == "forget":
            self.broker.forget(int(body["port"]), body.get("server_pid"))
            return {"ok": True}
        if op in {"claim", "unclaim"} and (self.closing.is_set() or (connected is not None and not connected())):
            raise RuntimeError("The broker request is not owned by a connected process.")
        if op == "claim":
            wait = body.get("wait_s", 0.0)
            return {"ok": True, **self.broker.claim(str(body["name"]), pid, body.get("info") or {},
                                                    timeout=None if wait is None else float(wait),
                                                    connected=lambda: not self.closing.is_set() and (connected is None or connected()))}
        if op == "cores":
            return {"ok": True, **self.broker.take_cores(pid, int(body["want"]))}
        if op == "give_back_cores":
            return {"ok": True, "released": self.broker.give_back_cores(str(body["lease"]))}
        if op == "unclaim":
            return {"ok": True, "released": self.broker.unclaim(str(body["name"]), pid)}
        return {"ok": False, "error": f"no such broker call: {op!r}"}


_INFO_FIELDS = ("base_url", "port", "pid", "backend", "adopted", "load_s", "warmup_s", "lease", "mtp",
                "mtp_note", "mmproj")


def info_dict(info: ServerInfo) -> dict[str, Any]:
    """A server as it crosses the wire."""
    return {**{k: getattr(info, k) for k in _INFO_FIELDS},
            "log_path": str(info.log_path) if info.log_path else None}


def info_fields(body: dict[str, Any]) -> dict[str, Any]:
    """The `ServerInfo` arguments in ``body``."""
    out = {k: body[k] for k in _INFO_FIELDS if k in body}
    if body.get("log_path"):
        out["log_path"] = Path(body["log_path"])
    return out


def spec_to_json(spec: ServerSpec) -> dict[str, Any]:
    """A spec as it crosses the wire; ``vision`` goes only when False, so a broker that does not know it reads every other spec."""
    return {f.name: str(v) if isinstance(v, Path) else v
            for f in dataclasses.fields(spec) if f.name != "process" and not (f.name == "vision" and spec.vision)
            for v in [getattr(spec, f.name)]}


def spec_from(body: dict[str, Any]) -> ServerSpec:
    """The spec ``spec_to_json`` wrote; a field a spec has no name for is refused."""
    names = {f.name for f in dataclasses.fields(ServerSpec)} - {"process"}
    unknown = sorted(set(body) - names)
    if unknown:
        raise ValueError(f"not server settings: {', '.join(unknown)}")
    return ServerSpec(**{k: tuple(v) if isinstance(v, list) else v for k, v in body.items()})


WIRE_BACKEND = {"build", "quiet", "sandboxed"}
"""What a caller of the machine's broker may say of the backend that starts its server: which named build (judged like
every other route to a binary), and whether it is quiet or sandboxed. Never which file to execute."""


def named_backend(wanted: dict[str, Any]) -> dict[str, Any]:
    """``wanted`` as the broker will build a backend from it; a path to a binary or a vendor directory, an option this
    broker has not got, or a sandbox switched off, is refused, so that the wire is no way round the policy that judges the
    binary."""
    unknown = sorted(set(wanted) - WIRE_BACKEND)
    if unknown:
        raise ValueError(f"the broker starts servers with its own binary: {', '.join(unknown)} may not be named over its socket")
    if wanted.get("sandboxed") is False:
        raise ValueError("a caller of the broker may not switch the sandbox of its server off")
    build = wanted.get("build")
    if build is not None and not (isinstance(build, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", build)):
        raise ValueError("a build is named by a plain name, never a path")
    return dict(wanted)


def wire_options(options: Any) -> None:
    """``options`` as a caller of the machine's broker may give them: the quantisation mode is the broker's own, and the
    backend is named, never a path (`named_backend`)."""
    if isinstance(options, dict):
        options.pop("iq", None)
        if isinstance(options.get("backend"), dict):
            options["backend"] = named_backend(options["backend"])


class RemoteBroker(Leasing):
    """The machine's broker, reached over its socket, for the servers of a `ServerManager` that keeps the machine's records."""

    def __init__(self, manager: ServerManager) -> None:
        self.manager = manager
        self.options = {"backend": manager.backend.options()}
        self.taken = {}

    def start(self, spec: ServerSpec, caller: Caller | None = None, *,
              timeout: float | None = None, options: dict[str, Any] | None = None) -> ServerInfo:
        """A server for ``spec`` from the broker, which waits for memory to start one."""
        claim = dict(caller.claim) if caller is not None and caller.claim else provenance.asked()
        reply = call("start", timeout=None, label=who(), claim=claim, spec=spec_to_json(spec),
                     timeout_s=timeout, options={**self.options, **(options or {})})
        info = ServerInfo(**info_fields(reply))
        if caller is not None and caller.on_event is not None:
            caller.on_event({"event": "ready", "port": info.port, "adopted": info.adopted})
        return info

    def lease(self, ask: Ask, *, timeout: float) -> Grant:
        """A lease on a server for ``ask``, queued behind the others until it has its turn."""
        reply = call("lease", timeout=None, purpose=ask.purpose, models=list(ask.models),
                     spec=dict(ask.spec), weight=ask.weight, label=ask.label or who(),
                     wait_s=timeout, port=ask.port, claim=dict(ask.claim or provenance.asked()),
                     behalf=ask.behalf, options={**self.options, **dict(ask.options)})
        return Grant(**{k: reply[k] for k in ("lease", "purpose", "model", "port", "base_url",
                                              "shared", "device")})

    def release(self, lease_id: str) -> bool:
        """Let go of a lease."""
        return bool(call("release", start=False, lease=lease_id)["released"])

    def stop(self, port: int, why: str = "", *, force: bool = False) -> dict[str, Any]:
        """Stop the server on ``port`` unless somebody still holds it."""
        return call("stop", start=False, port=port, why=why, force=force)

    def snapshot(self) -> dict[str, Any]:
        """The servers, holders and queue the machine's broker reports."""
        return call("status", start=False)

    def drop(self, info: ServerInfo, *, grace_s: float = 5.0) -> None:
        """Let go of the lease ``info`` was granted under."""
        self.taken.pop(info.lease, None)
        call("drop", info=info_dict(info), grace_s=grace_s, start=False)

    def escalate(self, spec: ServerSpec, growth: Growth, caller: Caller | None = None) -> ServerInfo:
        """Grow the server on ``spec.port`` as ``growth`` says."""
        reply = call("escalate", timeout=None, spec=spec_to_json(spec),
                     add_slots=growth.add_slots, room=growth.room, timeout_s=growth.timeout,
                     anyway=growth.anyway, options=dict(self.options))
        return ServerInfo(**info_fields(reply))

    def detach(self, info: ServerInfo) -> None:
        """Record the server under its own pid."""
        self.taken.pop(info.lease, None)
        call("detach", info=info_dict(info), start=False)


def broker_for(manager: Any) -> Any:
    """The broker ``manager`` starts servers through: the machine's, over its socket, when
    the manager keeps the machine's records and starts llama.cpp the ordinary way; else one
    that runs in this process over the manager's own records (also when the backend names a binary or a vendor
    directory, which the machine's broker is never told)."""
    backend = manager.backend
    if (os.environ.get(LOCAL_ENV) != "1" and type(backend) is LlamaServerBackend
            and Path(manager.state_file) == lease_file() and set(backend.options()) <= WIRE_BACKEND
            and backend.options().get("sandboxed") is not False):
        return RemoteBroker(manager)
    return Broker(manager)


def records_broker(manager: ServerManager) -> Broker:
    """A broker in this process over ``manager``'s records, to stop a server no running broker holds."""
    return Broker(manager)


def serve(*, idle_s: float = IDLE_S, quiet_s: float = QUIET_S, say=say_out,
          owned=None, ready=None) -> int:
    """Run this machine's broker until a quit signal, until it has had nothing to supervise
    for ``quiet_s``, or until its record is gone. Returns 0, also when one is running.

    A startup that raises leaves its cause at `failure_path` before the error goes on, so the
    client waiting for the record fails at once with it."""
    failing = spawned.Failing(failure_path(), ignore=(Busy,))
    try:
        with failing, only_one(home.state("broker.lock"), wait=False, announce=say):
            broker = Broker(idle_s=idle_s)
            broker.say = lambda line: say(line, flush=True)
            scanner = guarded.arm(broker.manager, broker)
            adopted = broker.adopt()
            server = _Server(broker, owned=owned)
            write_json(record_path(), {"pid": os.getpid(), "port": server.server_address[1],
                                       "token": server.token, "started": time.time(),
                                       "pid_started": server.runtime["pid_started"], "runtime": server.runtime})
            private_file(record_path())
            failing.started()
            if ready is not None:
                ready(server)
            say(f"broker on {DEFAULT_HOST}:{server.server_address[1]} (pid {os.getpid()}), "
                f"{len(broker.servers)} of {len(adopted)} running server(s) taken in")
            done = threading.Event()
            threading.Thread(target=_upkeep, args=(broker, done, server, quiet_s),
                             daemon=True).start()
            on_quit(lambda *_: threading.Thread(target=server.shutdown).start())
            try:
                server.serve_forever()
            finally:
                done.set()
                scanner.stop()
                server.server_close()
                if _record().get("pid") == os.getpid():
                    record_path().unlink(missing_ok=True)
    except Busy:
        say(f"a broker is already running (pid {_record().get('pid')})")
    return 0


def _upkeep(broker: Broker, done: threading.Event, server: _Server, quiet_s: float) -> None:
    """Reap every second, take in servers started since the last look every
    ``ADOPT_EVERY_S``, hand over when the selected runtime is newer than the code it runs
    and nothing it holds is lost by that, and stop the server once the broker's record is
    gone or it has had nothing to supervise for ``quiet_s``.

    A step that raises is reported and tried again on a later pass: this is the only thing
    that takes a dead server off the list, so nothing that fails in it may end it. Each step
    runs on a thread of its own, whose future holds whatever it raised."""
    failing: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="upkeep-step") as steps:

        def tried(name: str, step: Callable[[], Any]) -> Any:
            ran = steps.submit(step)
            if (why := ran.exception()) is None:
                failing.pop(name, None)
                return ran.result()
            line = f"broker upkeep: {name} failed and is tried again: {type(why).__name__}: {why}"
            if failing.get(name) != line:
                failing[name] = line
                broker.say(line)
            return None

        _passes(broker, done, server, quiet_s, tried)


def _passes(broker: Broker, done: threading.Event, server: _Server, quiet_s: float,
            tried: Callable[[str, Callable[[], Any]], Any]) -> None:
    """The upkeep's passes until the broker stops, each step run by ``tried``."""
    looked = busy = checked = time.monotonic()
    while not done.wait(REAP_EVERY_S) and not server.closing.is_set():
        tried("reap", broker.reap)
        now = time.monotonic()
        if now - looked >= ADOPT_EVERY_S:
            tried("adopt", broker.adopt)
            tried("keeping the leases", broker.keep_leases)
            looked = now
        if broker.supervising():
            busy = now
        if now - checked >= ADOPT_EVERY_S:
            checked = now
            if tried("handing over", lambda: runtime_age.is_older() and server.retiring(carrying=True)):
                broker.say("broker handing over: the selected runtime is newer than the code it runs; "
                           "the next call starts one on the selected runtime and its holders are taken in")
                return
        why = ("its record is gone" if _record().get("pid") != os.getpid()
               else f"nothing to supervise for {quiet_s:.0f}s" if now - busy >= quiet_s else "")
        if why:
            broker.say(f"broker stopping: {why}")
            server.shutdown()
            return


def _record() -> dict[str, Any]:
    held = read_json(record_path(), {})
    return held if isinstance(held, dict) else {}


def _connect(port: int):
    return socket.create_connection((DEFAULT_HOST, port), timeout=5.0)


def _send(record: dict[str, Any], body: dict[str, Any], *, timeout: float | None,
          expected: dict | None = None) -> dict[str, Any]:
    with _connect(int(record["port"])) as sock:
        sock.settimeout(timeout)
        if expected is not None:
            _decision_socket(sock, expected, wait=True)
        sock.sendall((json.dumps({**body, "token": record.get("token")}) + "\n").encode("utf-8"))
        with sock.makefile("rb") as reply:
            line = reply.readline()
    if not line:
        raise BrokerError("the broker closed the connection without answering")
    return json.loads(line)


def _answering() -> dict[str, Any] | None:
    record = _record()
    if not record or not procscan.alive(record.get("pid")):
        return None
    if record.get("pid_started") is not None and procscan.started_at(record["pid"]) != record["pid_started"]:
        return None
    try:
        reply = _send(record, {"op": "ping"}, timeout=5.0)
        if not reply.get("ok") or reply.get("pid") != record["pid"]:
            return None
        return {**record, "runtime": broker_runtime.reported(reply.get("runtime"))}
    except PermissionError as exc:
        raise BrokerError(
            f"Access to the registered broker (pid {record['pid']}) was denied; "
            "launch this client with authorized local socket access. "
            "The broker may still be running; do not start or stop a replacement."
        ) from exc
    except (OSError, ValueError, BrokerError):
        return None


def _reach(*, start: bool) -> dict[str, Any]:
    record = _answering()
    if record is not None:
        return record
    if not start:
        raise BrokerError("no broker is running on this machine")
    with maintenance.read():
        record = _answering()
        if record is not None:
            return record
        failure_path().unlink(missing_ok=True)
        ran = jobs.detach("poolhouse.serve.cli", ["broker"], log=log_path())
        try:
            return spawned.wait(
                spawned.child_of(ran), _answering, what="the broker", timeout_s=START_WAIT_S,
                watch=spawned.Watch(log=log_path(), poll_s=0.2, clean_exit_ends=False,
                                    failure=lambda: spawned.failure_in(failure_path(), 0.0, log=log_path())))
        except spawned.StartFailed as exc:
            raise BrokerError(str(exc)) from exc


def running() -> int | None:
    """The pid of the machine's broker when it answers, else ``None``."""
    record = _answering()
    return int(record["pid"]) if record else None


HANDOVER_WAIT_S = 15.0


def replace_stale() -> str:
    """Ask the machine's broker to hand over when it runs code older than the selected runtime, and wait for it to go.

    One of ``"no broker"``, ``"current"`` (it runs the selected runtime), ``"gone"`` (it handed over; the next call starts
    one on the selected runtime, which takes in the servers and their holders), or ``"busy"`` (it has work it cannot hand
    over; a newer broker asks again by itself every ``ADOPT_EVERY_S`` and goes when that work ends, and one too old to know
    that is kept until it is idle, like any other retirement).

    A request for cores goes first: the broker drops the grants of processes that have ended as it answers one, and a
    broker whose upkeep has died would otherwise hold them, and stay busy, for good.
    """
    record = _answering()
    if record is None:
        return "no broker"
    if not runtime_age.is_older(record["pid"]):
        return "current"
    with contextlib.suppress(BrokerError, OSError, RuntimeError, ValueError):   # one already retiring refuses it
        give_back_cores(cores(1)["lease"])
    born = record.get("pid_started")
    reply = _send(record, {"op": "idle-retire", "carrying": True, "pid": os.getpid()}, timeout=5.0,
                  expected={"pid": record["pid"], "started": born} if born is not None else None)
    if not reply.get("ok") or not reply.get("retiring"):
        return "busy"
    until = time.monotonic() + HANDOVER_WAIT_S
    while procscan.alive(record["pid"]) and procscan.started_at(record["pid"]) == born:
        if time.monotonic() >= until:
            return "busy"
        time.sleep(0.1)
    return "gone"


def _checked(op: str, start: bool) -> dict[str, Any]:
    record = _reach(start=start)
    runtime = broker_runtime.reported(record.get('runtime'))
    if op not in ('ping', 'status') and runtime['compatibility'] == 'incompatible':
        raise BrokerError(f"Broker protocol {runtime['protocol']} differs from client {broker_runtime.PROTOCOL}. "
                          + runtime['action'])
    return record


def call(op: str, *, timeout: float | None = 30.0, start: bool = True,
         **fields: Any) -> dict[str, Any]:
    """Send ``op`` to the broker, starting it first when ``start``. Raises `BrokerError`
    with the broker's own words when it refuses."""
    body = {"op": op, "pid": os.getpid(), **fields}
    try:
        reply = _send(_checked(op, start), body, timeout=timeout)
    except ConnectionRefusedError:
        if not start:
            raise
        reply = _send(_checked(op, True), body, timeout=timeout)  # it quit after the ping
    if not reply.get("ok"):
        raise _error(str(reply.get("kind") or ""))(
            str(reply.get("error") or f"the broker refused {op}"))
    return reply


def _decision_target(expected: dict) -> dict:
    if (not isinstance(expected, dict) or set(expected) != {"pid", "started", "instance", "port"}
            or type(expected["pid"]) is not int or expected["pid"] <= 0
            or type(expected["started"]) not in {int, float} or not math.isfinite(expected["started"])
            or expected["started"] <= 0 or type(expected["port"]) is not int or not 0 < expected["port"] < 65536
            or not isinstance(expected["instance"], str) or len(expected["instance"]) != 64
            or any(char not in "0123456789abcdef" for char in expected["instance"])):
        raise PermissionError("A decision worker requires its daemon-bound broker generation.")
    record = _record()
    if (record.get("pid") != expected["pid"] or record.get("pid_started") != expected["started"]
            or record.get("port") != expected["port"] or not isinstance(record.get("token"), str)):
        raise PermissionError("The broker locator does not match the daemon's owned launch.")
    return record


def _decision_socket(sock, expected: dict, *, wait: bool) -> None:
    until = time.monotonic() + 5
    while True:
        if not procscan.alive(expected["pid"]) or procscan.started_at(expected["pid"]) != expected["started"]:
            raise PermissionError("The decision broker process generation changed.")
        if owns_connection(expected["pid"], sock.getpeername(), sock.getsockname()):
            return
        if not wait or time.monotonic() >= until:
            raise PermissionError("The decision connection is not owned by its registered broker.")
        time.sleep(0.01)


def decision(request: dict, expected_broker: dict) -> dict:
    """One record through the exact broker from the private worker launch context."""
    if not isinstance(request, dict) or set(request) != {"permit_id", "request_id", "model_digest", "record"}:
        raise ValueError("A decision request contains only its permit and bounded record.")
    validate_record(request["record"])
    record = _decision_target(expected_broker)
    body = {"op": "decision", "pid": os.getpid(), "token": record["token"],
            "broker_instance": expected_broker["instance"], **request}
    raw = json.dumps(body, allow_nan=False).encode() + b"\n"
    if len(raw) > MAX_FRAME:
        raise ValueError("The decision request exceeds the fixed protocol size limit.")
    with _connect(expected_broker["port"]) as sock:
        sock.settimeout(None)
        _decision_socket(sock, expected_broker, wait=True)
        sock.sendall(raw)
        with sock.makefile("rb") as response:
            data = response.readline(MAX_FRAME + 1)
        if not data or len(data) > MAX_FRAME:
            raise InterruptedError("The decision broker did not return a bounded confirmed outcome.")
        _decision_socket(sock, expected_broker, wait=False)
        reply = json.loads(data)
        if (not isinstance(reply, dict) or reply.get("request_id") != request["request_id"]
                or reply.get("broker_instance") != expected_broker["instance"]):
            raise PermissionError("The decision outcome belongs to a different broker or request.")
        if reply.get("ok") is True:
            if set(reply) != {"ok", "result", "request_id", "broker_instance"}:
                raise ValueError("The broker returned an invalid decision outcome.")
            validate_result(reply["result"], request["record"])
        sock.sendall((json.dumps({"ack": request["request_id"], "broker_instance": expected_broker["instance"]}) + "\n").encode())
        if reply.get("ok") is not True:
            raise BrokerError(str(reply.get("error") or "The decision broker refused this record."))
        return reply["result"]


def _error(kind: str) -> type[Exception]:
    """The exception class named ``kind`` among the server failures; else `BrokerError`."""
    todo: list[type[Exception]] = [ServerFailed]
    seen: dict[str, type[Exception]] = {}
    while todo:
        one = todo.pop()
        seen[one.__name__] = one
        todo.extend(one.__subclasses__())
    return seen.get(kind, BrokerError)


def lease(purpose: str, models: list[str] | tuple[str, ...], *, reason: str,
          spec: dict[str, Any] | None = None, weight: int = 0, timeout: float = 600.0) -> Grant:
    """A server for ``purpose`` serving one of ``models``, held by this process until it
    calls `release` or ends. ``reason`` is why, in one line. Waits up to ``timeout`` seconds in
    the queue; ``weight`` is the bytes it will take when the weights are not on disk to measure."""
    reply = call("lease", timeout=None, purpose=purpose, models=list(models), spec=spec or {},
                 weight=weight, label=who(), wait_s=timeout, claim=provenance.asked(reason))
    return Grant(**{k: reply[k] for k in ("lease", "purpose", "model", "port", "base_url",
                                          "shared", "device")})


def release(lease_id: str) -> bool:
    """Let go of a lease. False when the broker held no such lease."""
    return bool(call("release", start=False, lease=lease_id)["released"])


def startup(port: int) -> dict[str, Any] | None:
    """Read retained native launch evidence without starting the broker or a model."""
    return call("startup", port=port, start=False).get("receipt")


def status(*, start: bool = False) -> dict[str, Any]:
    """The broker's servers, their holders, the queue and the claims."""
    reply = call("status", start=start)
    return {**reply, "runtime": broker_runtime.reported(reply.get("runtime"))}


def stop(port: int, why: str = "", *, force: bool = False) -> dict[str, Any]:
    """Stop the server on ``port``; refused while it is held, unless ``force``."""
    return call("stop", start=False, port=port, why=why, force=force)


def forget(port: int, server_pid: int | None) -> None:
    """Have the broker drop its copy of the record of a server that has ended, so it does not write it back."""
    call("forget", start=False, port=port, server_pid=server_pid)


def claim(name: str, info: dict[str, Any], *, timeout: float | None = 0.0) -> dict[str, Any]:
    """Hold ``name`` for this process, or learn who holds it (``granted`` says which)."""
    return call("claim", timeout=None if timeout is None else timeout + 30.0, name=name, info=info, wait_s=timeout)


def cores(want: int) -> dict[str, Any]:
    """Cores for this process to run tests on, out of what the running broker says is free.
    Raises `BrokerError` when no broker is running."""
    return call("cores", start=False, want=want)


def give_back_cores(lease: str) -> bool:
    """Let go of a core grant."""
    return bool(call("give_back_cores", start=False, lease=lease)["released"])


def unclaim(name: str) -> bool:
    """Let go of ``name`` if this process holds it."""
    return bool(call("unclaim", start=False, name=name)["released"])
