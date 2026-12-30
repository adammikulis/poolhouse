"""Every route the daemon answers on the LAN. `make_handler` builds the request handler
the HTTP server runs: jobs, files, models, availability, bench, serving, speech, the
device-to-device fetches, and a proxy in front of a model server on this machine's loopback.
The ``/ui/*`` paths are handed to `fleet.routes` through the `fleet.ui.UI` it was given.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shlex
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from importlib import import_module
from pathlib import Path
from typing import Any

from poolhouse import sealing, sentinel
from poolhouse.files import promote
from poolhouse.graph.guard import MAX_BODY
from poolhouse.hub import remote
from poolhouse.macauth import Verdict
from poolhouse.sentinel.adapters import watch_authenticator
from poolhouse.serve.engines import ENGINES
from poolhouse.speech import service as speech
from poolhouse.speech.protocols import ProviderError
from poolhouse.speech.service import as_json, transcribe

from . import (
    app_identity,
    callers,
    commands,
    device_auth,
    member_leases,
    member_view,
    member_watch,
    projects as project_routes,
    studio_device_routes,
    studio_library,
    studio_webhooks,
    tls,
)
from .availability import Availability, parse_window
from .daemon_control import protected
from .deciding import MAX_REQUEST, Deciding
from .device import device_report
from .files import (
    DIGEST_HEADER,
    FILE_CHUNK,
    Fetcher,
    file_digest,
    remember_digest,
    stream_digest,
)
from .framing import (
    MOST_BODY,
    MOST_UPLOAD,
    Limited,
    Malformed,
    addressed_to_this_machine,
    content_range,
    read_body,
    requested_range,
)
from .infer_proxy import InferProxy
from .jobs import DaemonError, JobRunner
from .measuring import SHIPPED, BenchHost, BenchRequest, Refused
from .models import Models
from .service_guard import ServiceGuard
from .service_pool import Pool, default as default_pool
from .serving import Hosting, NoRoom, ServeSettings, Serving
from .ui import routes as ui_routes
from .weights import ModelError

AGENT = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

AGENT_RUNS = "poolhouse.agent_devices"
"""What answers ``/agent-runs``: it speaks to the workspace board, a layer above this one, so it is loaded by name when asked."""


def submitter(handler: Any) -> str:
    """Who asked, for the label of a job: the device the node authorized and, when it named one, the agent behind the request."""
    agent = handler.headers.get("X-Poolhouse-Agent", "")
    return "/".join(p for p in (handler._member or "local", agent if AGENT.match(agent) else "") if p)


@dataclass
class Daemon:
    """What the daemon's routes answer from. ``bench`` is a `fleet.measuring.BenchHost`:
    with one, the daemon takes bench jobs (``POST /bench``), says what it can measure
    (``GET /bench``) and hands back what it measured (``GET /bench/export``). ``hosting`` is
    a `fleet.serving.Hosting`: with one and ``models``, ``POST /serve`` runs a model this
    machine holds."""

    runner: JobRunner
    files_root: Path
    token: str | Callable[[], str]
    name: str | Callable[[], str] = ""
    report: Callable[[], dict[str, Any]] = device_report
    fetcher: Fetcher | None = None
    ui: Any | None = None
    projects: project_routes.ProjectRegistry | None = None
    schedule: Availability | None = None
    on_paused: str = "stop"
    schedule_path: Path | None = None
    serving: Serving | None = None
    models: Models | None = None
    devices: Callable[[], list] = lambda: []
    bench: BenchHost | None = None
    hosting: Hosting | None = None
    decide: Deciding | None = None
    ui_from_lan: bool = False
    """Whether the web interface answers other machines. Off: it answers this one alone."""
    launcher_control: Callable[[], Any] | None = None
    service_identity: Callable[[], tls.Identity] | None = None
    members: Pool | None = None
    """Which compute services the node authorizes; by default the live node's."""
    command: Callable[[list[str]], list[str]] = commands.allowed
    """Which argv a ``POST /jobs`` may run, and in what form; raises ValueError to refuse."""
    member_box: Any = None
    """`poolhouse.isolation.member_box`, handed in by the daemon's command: the box another device's job runs in. None runs no other
    device's job."""


def _count(text: str, fallback: int, most: int = 1_000_000) -> int:
    """A query parameter as a whole number in ``0..most``; ``fallback`` for anything else."""
    return min(int(text), most) if text.isdigit() and len(text) < 12 else fallback


def make_handler(daemon: Daemon) -> type[BaseHTTPRequestHandler]:
    """The request handler class for ``daemon``."""
    runner, files_root, token, name = daemon.runner, daemon.files_root, daemon.token, daemon.name
    report, fetcher, ui, schedule = daemon.report, daemon.fetcher, daemon.ui, daemon.schedule
    on_paused, schedule_path, serving = daemon.on_paused, daemon.schedule_path, daemon.serving
    models = daemon.models
    bench, hosting, decide = daemon.bench, daemon.hosting, daemon.decide
    ui_from_lan = daemon.ui_from_lan
    command = daemon.command
    member_box = daemon.member_box
    roster = daemon.members or default_pool()

    def secrets_now() -> set[str]:
        """Every secret this machine answers to, read at request time."""
        own = token() if callable(token) else token
        return {own} if own else set()

    screen = callers.Screen(secrets_now, lambda: [device_auth.secret(device) for device in daemon.devices()],
                            roster, lambda auth: watch_authenticator(auth, sentinel.armed(), Verdict),
                            identity=daemon.service_identity)

    class Handler(InferProxy, ServiceGuard, Limited, BaseHTTPRequestHandler):
        server_version = "poolhouse-traind/0.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # quieter
            pass

        # -- helpers --
        def _token(self) -> str:
            """Read at request time, not captured at startup."""
            return token() if callable(token) else token

        def _name(self) -> str:
            """This machine's name, read at request time."""
            return name() if callable(name) else name

        _opening: tuple[bytes, Verdict, bool, Any] | None = None

        def _sealing(self) -> tuple[bytes, Verdict, bool] | None:
            """What seals this request's answer and opens its body, when it was signed and asked for."""
            held = self._opening
            return held[:3] if held is not None and held[3] is self.headers else None

        def _send(self, code: int, payload: Any, *, raw: bytes | None = None,
                  headers: dict[str, str] | None = None,
                  content_type: str = "") -> None:
            body = raw if raw is not None else json.dumps(payload).encode()
            headers = dict(headers or {})
            opening = self._sealing()
            if opening is not None and opening[2] and self.command != "HEAD":
                key, verdict, _ = opening
                body = sealing.seal(key, body, sealing.response_data(verdict.nonce, code))
                headers[sealing.HEADER] = "1"
            self.send_response(code)
            self.send_header("Content-Type", content_type or (
                "application/octet-stream" if raw is not None else "application/json"))
            self.send_header("Content-Length", str(len(body)))
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_file(self, target: Path, start: int = 0,
                       end: int | None = None, *, handle: Any = None) -> None:
            """Send a file without ever holding more than FILE_CHUNK of it; from ``handle`` when it is already open, which is then
            read and never ``target`` again."""
            size = os.fstat(handle.fileno()).st_size if handle is not None else target.stat().st_size
            if start and start >= size:
                self._send(416, {"error": "range beyond end of file",
                                 "size": size},
                           headers={"Content-Range": f"bytes */{size}"})
                return
            last = size - 1 if end is None else min(end, size - 1)
            length = max(0, last - start + 1)
            ranged = start > 0 or (end is not None and last < size - 1)
            self.send_response(206 if ranged else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header(DIGEST_HEADER, file_digest(target) if handle is None else stream_digest(handle))
            if ranged:
                self.send_header("Content-Range", f"bytes {start}-{last}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            remaining = length
            with nullcontext(handle) if handle is not None else target.open("rb") as fh:
                fh.seek(start)
                while remaining > 0:
                    self._service_current()
                    chunk = fh.read(min(FILE_CHUNK, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    remaining -= len(chunk)

        _screen = screen
        _serving = serving
        _roster = roster
        _service_secrets = staticmethod(secrets_now)

        def _body(self, most: int = MOST_BODY) -> bytes | None:
            """The request body, or None once a refusal for it has been sent."""
            try:
                return read_body(self, most)
            except Malformed as bad:
                self.close_connection = True
                self._send(bad.status, {"error": bad.message})
                return None

        # -- routes --

        def _requester(self) -> str:
            """The member whose request this is, or "" for the owner of this daemon. Set by `_guard`."""
            return "" if self._owner_service else self._member

        def _job(self, job_id: str):
            """The job ``job_id`` when the requester may see it, else None."""
            job = runner.jobs.get(job_id)
            return job if job is not None and member_view.owns(job.by, self._requester()) else None

        def _ui(self) -> bool:
            if ui is None or not self.path.startswith("/ui"):
                return False
            if not ui_from_lan and not addressed_to_this_machine("localhost",
                                                                 self.client_address[0]):
                self._send(403, {"error": "the web interface answers this machine only; "
                                          "start the daemon with --ui-from-lan to open it"})
                return True
            if not isinstance(self.connection, ssl.SSLSocket) and not addressed_to_this_machine(
                    "localhost", self.client_address[0]):
                self._send(403, {"error": "the web interface is served to other machines over "
                                          "TLS only; it signs in from the Poolhouse window of this computer"})
                return True
            return ui_routes(ui, self)

        def do_GET(self) -> None:
            if studio_webhooks.public(ui, self, None):
                return
            if self.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if self._proxy(None):
                return
            if self._ui():
                return
            parsed = urllib.parse.urlparse(self.path)
            path, q = parsed.path, urllib.parse.parse_qs(parsed.query)
            here = addressed_to_this_machine(self.headers.get("Host", ""),
                                             self.client_address[0])
            if path == "/health" and "Authorization" not in self.headers and not here:
                self._send(200, {"ok": True})
                return
            if not (path == "/health" and here and "Authorization" not in self.headers) \
                    and not self._guard():
                return
            if path == "/leases":
                return self._leases(path, b"")
            if project_routes.answer(self, daemon.projects, parsed):
                return
            if studio_device_routes.answer(self, ui, path, boxes=member_box) or studio_library.answer(self, ui, path):
                return
            if path == "/health":
                status = runner.status()
                status["running"] = [ident for ident in status["running"] if self._job(ident) is not None]
                sched = schedule.public() if schedule is not None else None
                if sched is not None and not sched["available"]:
                    status = {**status, "free": 0}
                root = getattr(daemon.ui, "root", None)
                # The proof is this daemon's signature under its owner's secret, so another device is given none.
                proof = app_identity.prove(root, self.headers.get(app_identity.HEADER, "")) if root and not self._requester() else ""
                said = {"ok": True, "name": self._name(), **({"proof": proof} if proof else {})}
                if self._guest:  # the models it may call, and nothing of this computer or its work
                    self._send(200, {**said, **({"serving": serving.public()} if serving is not None else {})})
                    return
                if ui is not None and ui.signed_only:  # what the app's identity check reads (`identity::valid_health`), and no more
                    self._send(200, {**said, **{key: status[key] for key in ("slots", "free", "busy")}})
                    return
                self._send(200, {**said, **status, **report(),
                                 **({"availability": sched} if sched else {}),
                                 **({"serving": serving.public()} if serving is not None
                                    else {})})
                return
            if path == "/models" or path.startswith("/models/"):
                return self._read_models(path)
            if path in {"/availability", "/jobs", "/speech/providers", "/bench", "/bench/export"} or path.startswith("/jobs/"):
                return self._read_jobs(path, q)
            return self._read_files(path)

        def _models(self):
            """The model store as this request's sender sees it (`fleet.model_sharing`)."""
            return models.for_another_device(files_root) if models is not None and self._requester() else models

        def _read_models(self, path):
            if path == "/models":
                if models is None:
                    self._send(501, {"error": "no model store on this daemon"})
                    return
                self._send(200, {"models": self._models().inventory(),
                                 "free_gb": models.free_gb(),
                                 "store": str(models.store)})
                return
            if path.startswith("/models/"):
                if models is None:
                    self._send(501, {"error": "no model store on this daemon"})
                    return
                wanted = urllib.parse.unquote(path[len("/models/"):])
                found = self._models().named(wanted) or self._models().find_draft(wanted)
                if found is None:
                    self._send(404, {"error": f"no model called {wanted!r}"})
                    return
                try:
                    start, end = requested_range(self.headers.get("Range", ""))
                except Malformed as bad:
                    self._send(bad.status, {"error": bad.message})
                    return
                self._send_file(found.path, start, end)
                return

        def _read_jobs(self, path, q):
            if path == "/availability":
                if schedule is None:
                    self._send(501, {"error": "no schedule on this daemon"})
                    return
                self._send(200, schedule.public())
                return
            if path == "/jobs":
                self._send(200, {"jobs": [job for job in runner.snapshot()
                                          if member_view.owns(job["by"], self._requester())]})
                return
            if path == "/speech/providers":
                self._send(200, speech.providers())
                return
            if path == "/bench":
                if bench is None:
                    self._send(501, {"error": "this daemon takes no bench jobs"})
                    return
                self._send(200, {"ok": True, "name": self._name(), **bench.report(),
                                 "jobs": [job for job in bench.snapshot()
                                          if member_view.owns(job["by"], self._requester())]})
                return
            if path == "/bench/export":
                self._read_export(q)
                return
            m = re.match(r"^/jobs/([^/]+)(/log|/metrics)?$", path)
            if m:
                job = self._job(m.group(1))
                if job is None:
                    self._send(404, {"error": "unknown job"})
                    return
                kind = m.group(2)
                if kind is None:
                    self._send(200, job.public())
                    return
                if kind == "/log":
                    n = _count(q.get("tail", ["200"])[0], 200)
                    p = runner.log_path(job.id)
                    text = ""
                    if p.exists():
                        text = "".join(p.read_text(errors="replace").splitlines(True)[-n:])
                    self._send(200, {"log": text})
                    return
                since = _count(q.get("since", ["0"])[0], 0)
                mp = runner.job_dir(job.id) / "metrics.jsonl"
                rows: list[Any] = []
                if mp.exists():
                    for line in mp.read_text(errors="replace").splitlines()[since:]:
                        with contextlib.suppress(json.JSONDecodeError):
                            rows.append(json.loads(line))
                self._send(200, {"metrics": rows, "next": since + len(rows)})
                return
            self._send(404, {"error": "no such route"})

        def _read_export(self, q):
            """``GET /bench/export``. A member reads what its own bench job kept: the runs from its start to its end."""
            if bench is None:
                self._send(501, {"error": "this daemon takes no bench jobs"})
                return
            named, member = q.get("job", [""])[0], self._requester()
            asked = self._job(named) if named else None
            if member and (asked is None or not asked.started_at):
                self._send(404, {"error": "name a bench job of yours that has started"})
                return
            try:
                out = bench.export(since="" if member else q.get("since", [""])[0], job=named,
                                   full=q.get("full", ["0"])[0] not in ("", "0"),
                                   anyway=q.get("anyway", ["0"])[0] not in ("", "0"))
            except DaemonError as e:
                self._send(400, {"error": str(e)})
                return
            if member and asked.finished_at:
                until = time.strftime("%FT%T", time.localtime(asked.finished_at))
                out["runs"] = [run for run in out["runs"] if str(run.get("at", ""))[:len(until)] <= until]
            self._send(200, {**out, "host": self._name()})

        def _read_files(self, path):
            m = re.match(r"^/fetch/([^/]+)$", path)
            if m:
                if fetcher is None:
                    self._send(501, {"error": "device-to-device fetch is not enabled"})
                    return
                fetch = fetcher.fetches.get(m.group(1))
                if fetch is None or not member_view.owns(fetch.by, self._requester()):
                    self._send(404, {"error": "unknown fetch"})
                    return
                self._send(200, fetch.public())
                return
            if path == "/fetch":
                if fetcher is None:
                    self._send(501, {"error": "device-to-device fetch is not enabled"})
                    return
                self._send(200, {"fetches": [f.public() for f in list(fetcher.fetches.values())
                                             if member_view.owns(f.by, self._requester())],
                                 **fetcher.status()})
                return
            if path.startswith("/files/"):
                relpath, member = path[len("/files/"):], self._requester()
                try:
                    target = member_view.file_path(files_root, runner.jobs, relpath, member)
                except DaemonError as e:
                    self._send(400, {"error": str(e)})
                    return
                if not target.is_file():
                    self._send(404, {"error": "not found"})
                    return
                try:
                    start, end = requested_range(self.headers.get("Range", ""))
                except Malformed as bad:
                    self._send(bad.status, {"error": bad.message})
                    return
                if member and member_view.in_home(relpath) and member_view.linkless():
                    try:
                        handle = member_view.open_mine(files_root, member, relpath)
                    except DaemonError:
                        self._send(404, {"error": "not found"})
                        return
                    with handle:
                        self._send_file(target, start, end, handle=handle)
                    return
                self._send_file(target, start, end)
                return
            self._send(404, {"error": "no such route"})

        do_HEAD = do_GET

        def _decide(self, body: bytes) -> None:
            """Answer ``POST /decide``."""
            if decide is None:
                self._send(501, {"error": "this daemon makes no decisions"})
                return
            if len(body) > MAX_REQUEST:
                self.close_connection = True
                self._send(413, {"error": f"at most {MAX_REQUEST} bytes"})
                return
            try:
                asked = json.loads(body or b"{}")
            except ValueError:
                self._send(400, {"error": "the body is not JSON"})
                return
            status, payload = decide.answer(asked)
            self._send(status, payload)

        def do_POST(self) -> None:
            if self.path.startswith("/studio/ingest/"):
                body = self._body(MAX_BODY)
                if body is not None:
                    studio_webhooks.public(ui, self, body)
                return
            if daemon.launcher_control and daemon.launcher_control().route(self):
                return
            if self._ui():
                return
            body = self._body()
            if body is None or self._proxy(body):
                return
            if not self._guard(body):
                return
            body = self._unsealed(body)
            if body is None:
                return
            if studio_device_routes.answer(self, ui, self.path.split("?")[0], body, member_box) or studio_library.answer(self, ui, self.path.split("?")[0], body):
                return
            if self.path == "/agent-runs" and import_module(AGENT_RUNS).answer(self, body):
                return
            try:
                self._route_post(body or b"{}")
            except Malformed as bad:
                self._send(bad.status, {"error": bad.message})

        def _object(self, body: bytes) -> dict[str, Any]:
            """The JSON object a request body holds; `Malformed` for anything else."""
            try:
                got = json.loads(body or b"{}")
            except ValueError:
                raise Malformed(400, "the body is not JSON") from None
            if not isinstance(got, dict):
                raise Malformed(400, "the body is not a JSON object")
            return got

        def _leases(self, path: str, body: bytes) -> None:
            if hosting is None:
                self._send(501, {"error": "this daemon serves no models"})
                return
            member_leases.answer(self, hosting.member_leases, path, body)

        def _route_post(self, body: bytes) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path.startswith("/leases"):
                self._leases(parsed.path, body)
                return
            if parsed.path == "/decide":
                self._decide(body)
                return
            routes = {"/speech/transcribe": self._post_speech, "/jobs": self._post_jobs,
                      "/bench": self._post_jobs, "/models/get": self._post_jobs,
                      "/availability": self._post_schedule, "/fetch": self._post_fetch,
                      "/serve": self._post_serve}
            if route := routes.get(parsed.path):
                route(body, parsed)
                return
            m = re.match(r"^/jobs/([^/]+)/stop$", parsed.path)
            if m:
                if self._job(m.group(1)) is None:
                    self._send(404, {"error": "unknown job"})
                    return
                try:
                    job = runner.stop(m.group(1))
                except DaemonError as e:
                    self._send(404, {"error": str(e)})
                    return
                self._send(200, job.public())
                return
            self._send(404, {"error": "no such route"})

        def _post_speech(self, body, parsed):
            if parsed.path == "/speech/transcribe":
                want = urllib.parse.parse_qs(parsed.query)
                try:
                    heard = transcribe(body,
                                       provider=want.get("provider", [""])[0] or None,
                                       language=want.get("language", [""])[0] or None)
                except ProviderError as e:
                    self._send(503, {"error": str(e)})
                    return
                self._send(200, as_json(heard))
                return

        def _submit(self, name, argv, files=(), details=""):
            """Queue ``argv`` as the sender's job and answer it: in the owner's files for the owner, and for another device in its own folder
            inside the box (`isolation.member_box`), the ``files`` it shipped (flag, filename, text) written into the job's output.
            ``details`` is the text the sender sent with it, which `member_watch` reads when another device sent the work."""
            member = self._requester()
            mine, confine, job_id = member_view.home(files_root, member), None, None
            folder, placed = str(mine), []
            if member:
                why = member_box.unavailable() if member_box is not None else "this device runs no other device's job"
                if why:
                    self._send(503, {"error": why})
                    return
                shared = files_root / member_view.SHARED
                # The owner's token, the other members' files and the measuring store, wherever ``--root`` puts them.
                hidden = (runner.root, files_root, *((bench.home,) if bench is not None else ()))
                confine = lambda made: member_box.confine(mine, made, shared=shared, hidden=hidden)  # noqa: E731
                job_id, folder, placed = member_view.new_job(files_root, member, files)
            job = runner.submit(name, command([*argv, *placed]), folder, by=submitter(self), confine=confine, job_id=job_id)
            member_watch.sent(self, roster, runner, job, details)
            self._send(201, job.public())

        def _post_jobs(self, body, parsed):
            if parsed.path == "/jobs":
                try:
                    req = self._object(body)
                    if req.get("cwd") or req.get("env"):
                        raise ValueError("a job runs in the daemon's own folder and "
                                         "environment; cwd and env are not accepted")
                    argv = req.get("argv")
                    if isinstance(argv, str):
                        argv = shlex.split(argv)
                    self._submit(req.get("name", ""), argv or [])
                except (DaemonError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                return
            if parsed.path == "/bench":
                if bench is None:
                    self._send(501, {"error": "this daemon takes no bench jobs"})
                    return
                try:
                    asked = BenchRequest.from_request(self._object(body))
                    if self._requester():
                        # Another device's benchmark is its job: boxed, in its own folder, with a measuring store of its own.
                        bench.admit(asked)
                        self._submit(asked.name, ["python", "-m", "poolhouse.bench", *asked.argv],
                                     [(flag, SHIPPED[flag], text) for flag, text in asked.files.items()],
                                     details=body.decode("utf-8", "replace"))
                        return
                    job = bench.submit(asked)
                except Refused as e:
                    # The reason a measuring lock gives names the job that holds it, which may be another's.
                    why = f"{self._name()} is measuring already" if e.kind == "lock" and self._requester() else str(e)
                    self._send(409, {"error": why, "refused": e.kind})
                    return
                except (DaemonError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                    return
                if held := bench.runner.jobs.get(job.id):
                    job.by = bench.runner.label(held, submitter(self)).by
                self._send(201, job.public())
                return
            if parsed.path == "/models/get":
                req = self._object(body)
                if models is None:
                    self._send(501, {"error": "no model store on this daemon"})
                    return
                try:
                    # Another device's download carries no token of this computer's (`hub.remote.anonymous`).
                    with remote.anonymous() if self._requester() else nullcontext():
                        got = self._models().ensure(str(req.get("name") or ""),
                                                    source=str(req.get("source") or ""),
                                                    autodownload=bool(req.get("autodownload", True)))
                except (ModelError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                    return
                self._send(200, got.public())
                return

        def _post_schedule(self, body, parsed):
            if parsed.path == "/availability":
                if schedule is None:
                    self._send(501, {"error": "no schedule on this daemon"})
                    return
                req = self._object(body)
                action = str(req.get("action") or "")
                member = self._requester()
                if member and action not in ("pause", "resume", "reserve", "release"):
                    self._send(403, {"error": "only this device's owner changes the hours it takes work"})
                    return
                try:
                    if action == "pause":
                        minutes = req.get("minutes")
                        schedule.pause(minutes=float(minutes) if minutes else None,
                                       reason=str(req.get("reason") or ""), by=member)
                        if on_paused == "stop" and not member:   # another device's pause ends nobody's running work
                            runner.stop_running()
                    elif action == "resume":
                        schedule.resume(by=member)
                    elif action == "reserve":
                        schedule.reserve(str(req.get("holder") or "someone"),
                                         float(req.get("seconds") or 3600),
                                         str(req.get("reason") or ""), by=member)
                    elif action == "release":
                        schedule.release(str(req.get("holder") or ""), by=member)
                    elif action == "window":
                        schedule.windows.append(
                            parse_window(str(req.get("spec") or ""),
                                         busy=bool(req.get("busy", True))))
                    elif action == "clear_windows":
                        schedule.windows.clear()
                    else:
                        raise DaemonError(f"unknown action {action!r}")
                except (DaemonError, ValueError, PermissionError) as e:
                    self._send(403 if member and action == "resume" else 400, {"error": str(e)})
                    return
                if schedule_path is not None:
                    schedule.save(schedule_path)
                self._send(200, schedule.public())
                return

        def _post_fetch(self, body, parsed):
            if parsed.path == "/fetch":
                if fetcher is None:
                    self._send(501, {"error": "device-to-device fetch is not enabled"})
                    return
                try:
                    req = self._object(body)
                    if "from_url" in req or "url" in req or "token" in req:
                        self._send(400, {"error": "name the source member, not a URL: a "
                                                  "route that fetches any URL it is "
                                                  "given is a forgery primitive"})
                        return
                    source = str(req.get("member") or "")
                    relpath = str(req.get("relpath") or "")
                    if not source or not relpath:
                        raise DaemonError("both 'member' and 'relpath' are required")
                    to, member = str(req.get("to") or relpath), self._requester()
                    if member:
                        # This device fetches as itself, so for a member it reads only what the source shares with every member.
                        if not relpath.startswith(member_view.SHARED + "/"):
                            raise DaemonError("a member has this device fetch only from a source's shared folder")
                        member_view.file_path(files_root, runner.jobs, to, member, write=True)
                        to = f"{member_view.MEMBERS}/{member}/{to}"
                    fetch = fetcher.start(source=source, relpath=relpath, to=to,
                                          sha256=str(req.get("sha256") or ""), by=member)
                except (DaemonError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                    return
                self._send(202, fetch.public())
                return

        def _post_serve(self, body, parsed):
            if parsed.path == "/serve":
                if hosting is None or models is None:
                    self._send(501, {"error": "this daemon serves no models"})
                    return
                try:
                    req = self._object(body)
                    wanted = str(req.get("model") or "")
                    context = int(req.get("context") or 0)
                    parallel = max(1, int(req.get("parallel") or 1))
                    engine = str(req.get("engine") or "")
                except (TypeError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                    return
                if not wanted:
                    self._send(400, {"error": "name the model"})
                    return
                if engine and engine not in ENGINES:
                    self._send(400, {"error": f"unknown engine {engine!r}; available engines: "
                                              f"{', '.join(sorted(ENGINES))}"})
                    return
                found = self._models().named(wanted)
                if found is None:
                    self._send(404, {"error": f"no model called {wanted!r} on this "
                                              f"machine"})
                    return
                running = hosting.already(found.name)
                if running is not None:
                    self._send(200, running.public())
                    return
                try:
                    served = hosting.start(found.path, ServeSettings(name=found.name, context=context,
                                           parallel=parallel, room=int(report().get("room_bytes") or 0),
                                           engine=engine))
                except NoRoom as e:
                    self._send(409, {"error": str(e), "refused": "room"})
                    return
                except (OSError, RuntimeError, ValueError) as e:
                    self._send(502, {"error": str(e)})
                    return
                self._send(201, served.public())
                return

        def do_DELETE(self) -> None:
            if self._ui():
                return
            self._send(404, {"error": "no such route"})

        def do_PUT(self) -> None:
            if self._ui():
                return
            body = self._body(MOST_UPLOAD)
            if body is None or not self._guard(body):
                return
            body = self._unsealed(body)
            if body is None:
                return
            parsed = urllib.parse.urlparse(self.path)
            if studio_device_routes.answer(self, ui, parsed.path, body, member_box):
                return
            if not parsed.path.startswith("/files/"):
                self._send(404, {"error": "no such route"})
                return
            relpath, member = parsed.path[len("/files/"):], self._requester()
            complete = self.headers.get("X-Poolhouse-Complete", "1") == "1"
            want = self.headers.get(DIGEST_HEADER, "").strip().lower()
            try:
                target = member_view.file_path(files_root, runner.jobs, relpath, member, write=True)
                offset, _ = content_range(self.headers.get("Content-Range", ""), len(body))
                if member and member_view.linkless():   # a member's home, written without following a link a job planted
                    status, answer, headers = member_view.upload(files_root, member, relpath, body, offset=offset, complete=complete,
                                                                 want=want)
                    self._send(status, answer, headers=headers)
                    return
            except DaemonError as e:
                self._send(400, {"error": str(e)})
                return
            except Malformed as bad:
                self._send(bad.status, {"error": bad.message})
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_suffix(target.suffix + ".part")
            held = partial.stat().st_size if partial.exists() else 0
            if offset > held:
                self._send(416, {"error": "cannot resume past what this daemon holds",
                                 "held": held, "requested_offset": offset},
                           headers={"Content-Range": f"bytes */{held}"})
                return
            mode = "r+b" if offset else "wb"
            with partial.open(mode) as fh:
                if offset:
                    fh.seek(offset)
                fh.write(body)
            if complete:
                got = file_digest(partial) if want else ""
                if want and not secrets.compare_digest(got, want):
                    partial.unlink(missing_ok=True)
                    self._send(422, {"error": "checksum mismatch, upload discarded",
                                     "expected": want, "got": got})
                    return
                promote(partial, target)
                size = target.stat().st_size
                if got:
                    remember_digest(target, got)
                self._send(200, {"ok": True, "path": str(target), "bytes": size,
                                 "sha256": got or file_digest(target)})
            else:
                self._send(200, {"ok": True, "partial": str(partial),
                                 "bytes": partial.stat().st_size})

    for verb in ("GET", "HEAD", "POST", "PUT", "DELETE"):
        method_name = "do_" + verb
        setattr(Handler, method_name, protected(getattr(Handler, method_name), daemon.launcher_control))
    return Handler
