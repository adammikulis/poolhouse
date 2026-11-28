"""Every route the daemon answers on the LAN. `make_handler` builds the request handler
the HTTP server runs: jobs, files, models, availability, bench, serving, speech, the
device-to-device fetches, and a proxy in front of a model server on this machine's loopback.
The ``/ui/*`` paths are handed to `fleet.routes` through the `fleet.ui.UI` it was given.
"""

from __future__ import annotations

import contextlib
import json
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
from pathlib import Path
from typing import Any

from poolhouse import gate, sealing, sentinel, serverkeys
from poolhouse.files import promote
from poolhouse.graph.guard import MAX_BODY
from poolhouse.http import _open
from poolhouse.macauth import Verdict
from poolhouse.sentinel.adapters import watch_authenticator
from poolhouse.speech import service as speech
from poolhouse.speech.protocols import ProviderError
from poolhouse.speech.service import as_json, transcribe

from . import (
    app_identity,
    callers,
    commands,
    device_auth,
    member_view,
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
    safe_relpath,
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
from .jobs import DaemonError, JobRunner
from .measuring import BenchHost, Job as BenchJob, Refused
from .models import Models
from .service_guard import ServiceGuard
from .service_pool import Pool, default as default_pool
from .serving import Hosting, NoRoom, ServeSettings, Serving
from .ui import routes as ui_routes
from .weights import ModelError

INFER_CHUNK = 1 << 13
INFER_TIMEOUT = 600.0
PROXY_READS = re.compile(r"/(health|v1/health|props|models|v1/models(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)?|metrics|slots)"
                         r"(\?[^\s#]*)?")
"""Model-server paths the proxy only reads: a write to ``/slots`` saves or erases a cache. ``/slots`` is cut down to capacity."""
PROXY_CALLS = re.compile(r"/(v1/(chat/completions|completions|embeddings|rerank|responses|messages(/count_tokens)?|"
                         r"audio/transcriptions|tokenize|infill)|completions?|chat/completions|tokenize|detokenize|"
                         r"embeddings?|rerank(ing)?|infill|apply-template)(\?[^\s#]*)?")
"""Model-server paths a request may be sent to. Anything in neither list is not passed on: a model server's other routes can
hold what somebody else asked it, and its controls (Strata's ``/v1/load``, ``/v1/unload``, ``/v1/vram``) change the server itself."""
AGENT = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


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
    roster = daemon.members or default_pool()

    def secrets_now() -> set[str]:
        """Every secret this machine answers to, read at request time."""
        own = token() if callable(token) else token
        return {own} if own else set()

    screen = callers.Screen(secrets_now, lambda: [device_auth.secret(device) for device in daemon.devices()],
                            roster, lambda auth: watch_authenticator(auth, sentinel.armed(), Verdict),
                            identity=daemon.service_identity)

    class Handler(ServiceGuard, Limited, BaseHTTPRequestHandler):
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
                       end: int | None = None) -> None:
            """Send a file without ever holding more than FILE_CHUNK of it."""
            size = target.stat().st_size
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
            self.send_header(DIGEST_HEADER, file_digest(target))
            if ranged:
                self.send_header("Content-Range", f"bytes {start}-{last}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            remaining = length
            with target.open("rb") as fh:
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

        # -- inference proxy --
        def _proxy(self, body: bytes | None) -> bool:
            """Forward /infer/* to a model server on this machine's loopback.

            The model server stays on 127.0.0.1. This route is the only LAN-exposed
            one, and it already requires the bearer token.
            """
            if serving is None or not (self.path == "/infer" or self.path.startswith(
                    ("/infer/", "/infer?"))):
                return False
            if not self._guard(body):
                return True
            if body is not None:   # a read has no body to open
                body = self._unsealed(body)
                if body is None:
                    return True
            rest = self.path[len("/infer"):] or "/"
            rest = "/" + rest if rest.startswith("?") else rest
            passed = PROXY_READS if self.command in ("GET", "HEAD") else PROXY_CALLS
            if not passed.fullmatch(rest):
                self._send(403, {"error": "that path is not one the proxy passes on"})
                return True
            parsed = urllib.parse.urlparse(rest)
            model = urllib.parse.parse_qs(parsed.query).get("poolhouse_model", [""])[0]
            port = serving.port_for(model)
            if port is None:
                self._send(503, {"error": "no model server is running on this machine"})
                return True

            upstream = urllib.request.Request(
                f"http://127.0.0.1:{port}{rest}", data=body or None, method=self.command)
            if leased := serverkeys.for_url(upstream.full_url):
                upstream.add_header("Authorization", f"Bearer {leased}")
            for name, value in self.headers.items():
                if name.lower() in ("authorization", "host", "content-length",
                                    "connection", "x-poolhouse-ui", "accept-encoding"):
                    continue
                upstream.add_header(name, value)
            if body:
                upstream.add_header("Content-Length", str(len(body)))

            where = f"http://127.0.0.1:{port}{rest}"
            try:
                with gate.turn(where) if gate.is_generation(where) else nullcontext():
                    return self._forward(upstream)
            except gate.QueueTimeout as exc:
                self._send(429, {"error": str(exc)})
                return True

        def _forward(self, upstream: urllib.request.Request) -> bool:
            """Relay ``upstream`` to the caller as it is generated."""
            try:
                def destination(url):
                    if url != upstream.full_url:
                        raise urllib.error.URLError("the model proxy cannot redirect")
                    return url
                response = _open(upstream, INFER_TIMEOUT, destination)
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                self._send(exc.code, None, raw=raw,
                           content_type=exc.headers.get("Content-Type",
                                                        "application/json"))
                return True
            except (urllib.error.URLError, OSError) as exc:
                self._send(502, {"error": f"the model server did not answer: {exc}"})
                return True

            kind = response.headers.get("Content-Type", "application/json")
            if urllib.parse.urlsplit(upstream.full_url).path == "/slots":
                with response:
                    return self._send_slots(response.status, response.read())
            opening = self._sealing()
            if opening is not None and opening[2] and "event-stream" not in kind:
                with response:
                    self._send(response.status, None, raw=response.read(), content_type=kind)
                return True
            self.send_response(response.status)
            self.send_header("Content-Type", kind)
            self.send_header("Connection", "close")
            self.end_headers()
            # read1, not read: read(n) blocks until it has n bytes, and a token is
            # tens of bytes, so the whole completion would arrive at once.
            read = getattr(response, "read1", response.read)
            try:
                while True:
                    self._service_current()
                    block = read(INFER_CHUNK)
                    self._service_current()
                    if not block:
                        break
                    self.wfile.write(block)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                # The caller hung up. Closing the upstream is what tells llama.cpp to
                # stop generating; without it the card keeps working for nobody.
                pass
            finally:
                response.close()
            return True

        def _send_slots(self, status: int, raw: bytes) -> bool:
            """Answer a ``/slots`` read with each slot's capacity and none of its text."""
            try:
                shown = member_view.slots(raw) if self.command != "HEAD" else b""
            except ValueError:
                self._send(502, {"error": "the model server's slots could not be read"})
                return True
            self._send(status, None, raw=shown, content_type="application/json")
            return True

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
            if project_routes.answer(self, daemon.projects, parsed):
                return
            if studio_device_routes.answer(self, ui, path) or studio_library.answer(self, ui, path):
                return
            if path == "/health":
                status = runner.status()
                status["running"] = [ident for ident in status["running"] if self._job(ident) is not None]
                sched = schedule.public() if schedule is not None else None
                if sched is not None and not sched["available"]:
                    status = {**status, "free": 0}
                root = getattr(daemon.ui, "root", None)
                proof = app_identity.prove(root, self.headers.get(app_identity.HEADER, "")) if root else ""
                self._send(200, {"ok": True, "name": self._name(), **({"proof": proof} if proof else {}),
                                 **status, **report(),
                                 **({"availability": sched} if sched else {}),
                                 **({"serving": serving.public()} if serving is not None
                                    else {})})
                return
            if path == "/models" or path.startswith("/models/"):
                return self._read_models(path)
            if path in {"/availability", "/jobs", "/speech/providers", "/bench", "/bench/export"} or path.startswith("/jobs/"):
                return self._read_jobs(path, q)
            return self._read_files(path)

        def _read_models(self, path):
            if path == "/models":
                if models is None:
                    self._send(501, {"error": "no model store on this daemon"})
                    return
                self._send(200, {"models": models.inventory(),
                                 "free_gb": models.free_gb(),
                                 "store": str(models.store)})
                return
            if path.startswith("/models/"):
                if models is None:
                    self._send(501, {"error": "no model store on this daemon"})
                    return
                wanted = urllib.parse.unquote(path[len("/models/"):])
                found = models.find(wanted) or models.find_draft(wanted)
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
                try:
                    target = member_view.file_path(files_root, runner.jobs, path[len("/files/"):], self._requester())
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
            if studio_device_routes.answer(self, ui, self.path.split("?")[0], body) or studio_library.answer(self, ui, self.path.split("?")[0], body):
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

        def _route_post(self, body: bytes) -> None:
            parsed = urllib.parse.urlparse(self.path)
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
                    job = runner.label(runner.submit(req.get("name", ""), command(argv or []),
                                                     str(member_view.home(files_root, self._requester()))),
                                       submitter(self))
                except (DaemonError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                    return
                self._send(201, job.public())
                return
            if parsed.path == "/bench":
                if bench is None:
                    self._send(501, {"error": "this daemon takes no bench jobs"})
                    return
                try:
                    job = bench.submit(BenchJob.from_request(self._object(body)))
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
                if models is None:
                    self._send(501, {"error": "no model store on this daemon"})
                    return
                req = self._object(body)
                try:
                    got = models.ensure(str(req.get("name") or ""),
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
                try:
                    if action == "pause":
                        minutes = req.get("minutes")
                        schedule.pause(minutes=float(minutes) if minutes else None,
                                       reason=str(req.get("reason") or ""))
                        if on_paused == "stop":
                            runner.stop_running()
                    elif action == "resume":
                        schedule.resume()
                    elif action == "reserve":
                        schedule.reserve(str(req.get("holder") or "someone"),
                                         float(req.get("seconds") or 3600),
                                         str(req.get("reason") or ""))
                    elif action == "release":
                        schedule.release(str(req.get("holder") or ""))
                    elif action == "window":
                        schedule.windows.append(
                            parse_window(str(req.get("spec") or ""),
                                         busy=bool(req.get("busy", True))))
                    elif action == "clear_windows":
                        schedule.windows.clear()
                    else:
                        raise DaemonError(f"unknown action {action!r}")
                except (DaemonError, ValueError, PermissionError) as e:
                    self._send(400, {"error": str(e)})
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
                        safe_relpath(member_view.home(files_root, member), to)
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
                except (TypeError, ValueError) as e:
                    self._send(400, {"error": str(e)})
                    return
                if not wanted:
                    self._send(400, {"error": "name the model"})
                    return
                found = models.find(wanted)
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
                                           parallel=parallel, room=int(report().get("room_bytes") or 0)))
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
            if studio_device_routes.answer(self, ui, parsed.path, body):
                return
            if not parsed.path.startswith("/files/"):
                self._send(404, {"error": "no such route"})
                return
            try:
                target = member_view.file_path(files_root, runner.jobs, parsed.path[len("/files/"):], self._requester(),
                                               write=True)
                offset, _ = content_range(self.headers.get("Content-Range", ""), len(body))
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
            if self.headers.get("X-Poolhouse-Complete", "1") == "1":
                want = self.headers.get(DIGEST_HEADER, "").strip().lower()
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
