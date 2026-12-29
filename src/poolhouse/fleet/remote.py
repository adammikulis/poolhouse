"""Client for one fleet daemon on another machine."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from poolhouse import home
from poolhouse.files import promote, sha256_file
from poolhouse.http import (
    ONCE,
    Options,
    Retry,
    ServerError,
    ServerUnreachable,
    open_stream,
    request_bytes,
)

from . import service_pool, tls
from .onboard.lan import DEFAULT_HTTP_PORT, primary_ip, secure_scheme

if TYPE_CHECKING:
    from poolhouse.speech.protocols import Transcript

CHUNK = 8 << 20          # 8MB: big enough to be fast, small enough to resume cheaply
DIGEST_HEADER = "X-Poolhouse-SHA256"

# A read is safe to send again; an unreachable member is not worth waiting on twice.
READS = Retry(tries=3, when_unreachable=False)


class DiscoveryError(RuntimeError):
    """No current compute service matches what was asked for."""


@dataclass
class Beacon:
    """One compute service, as the node authorizes it and as its own health report describes it."""

    name: str
    port: int = DEFAULT_HTTP_PORT
    device: dict[str, Any] = field(default_factory=dict)
    busy: bool = False
    queued: int = 0
    slots: int = 1
    free: int = 1
    host: str = ""
    hostname: str = ""
    instance: str = ""
    """The node's generation for this service binding."""
    machine: str = ""
    """The node's device id for the service."""
    cert: str = ""
    """The service certificate, base64 DER, which members pin."""


def certificate_fingerprint(cert: str) -> str:
    """The SHA-256 fingerprint of a certificate given as base64 DER, or ``""`` when it is not base64."""
    try:
        return hashlib.sha256(base64.b64decode(cert, validate=True)).hexdigest()
    except (ValueError, TypeError):
        return ""


DEFAULT_REQUEST = Options(timeout=None)
LEASE_CALL_S = 15.0
"""The longest one call about a lease waits, so that a device that stopped answering is found before the lease runs out."""
AGENT_ENV = "POOLHOUSE_WORKSPACE_AGENT"
AGENT_HEADER = "X-Poolhouse-Agent"


def device_address(member, declared: str) -> bool:
    """Whether an origin names the authenticated device endpoint."""
    beacon = member.beacon
    if not beacon or not beacon.cert or not beacon.machine:
        return False
    try:
        observed, named = urllib.parse.urlsplit(member.base_url), urllib.parse.urlsplit(declared)
        if (named.scheme != 'https' or observed.scheme != 'https' or named.port != observed.port
                or named.username or named.password or named.path not in ('', '/')
                or named.query or named.fragment):
            return False
        if declared.rstrip('/') == member.base_url.rstrip('/'):
            return True
        if beacon.machine != home.machine_id():
            return False
        return same_machine_host(member.base_url, declared)  # this machine's beacon under loopback or LAN name
    except ValueError:
        return False


def same_machine_host(first: str, second: str) -> bool:
    """Whether two origins on one port name this machine, by loopback or by its LAN address."""
    try:
        one, two = urllib.parse.urlsplit(first), urllib.parse.urlsplit(second)
        if one.port != two.port:
            return False
        here = {primary_ip(), *(h for h in (one.hostname, two.hostname)
                                if ipaddress.ip_address(h).is_loopback)}
        return one.hostname in here and two.hostname in here
    except ValueError:
        return False


def range_total(content_range: str) -> int | None:
    """Total size out of a ``bytes */N`` or ``bytes a-b/N`` header."""
    _, _, tail = content_range.partition("/")
    try:
        return int(tail)
    except ValueError:
        return None


class MemberError(ServerError):
    """One request to one member did not work."""


NO_SERVICES = (PermissionError, MemberError, OSError, tls.TlsUnavailable)
"""What asking for the pool's compute services raises when there are none to use: the node authorizes none, a member does not answer,
or this device has no certificate to present."""


def _member_error(where: str, exc: ServerError) -> MemberError:
    """One member's failure, said the way its callers read it."""
    if isinstance(exc, ServerUnreachable):
        return MemberError(f"{where} -> unreachable: {exc}")
    return MemberError(f"{where} -> {exc.status}: {exc.body[:400]}",
                     status=exc.status, body=exc.body, headers=exc.headers)


class Member:
    def __init__(self, base_url: str, token: str, *, timeout: float = 60.0,  # noqa: PLR0913 - the facts of one member
                 beacon: Beacon | None = None, identity: tls.Identity | None = None,
                 pool: service_pool.Pool | None = None) -> None:
        if not secure_scheme(base_url):
            raise ValueError(f"a member is reached over https, or http on this machine only: {base_url}")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.beacon = beacon
        self._identity = identity
        self._pool = pool or service_pool.default()
        """The node pool this member's service is authorized by: the one of the daemon that made it, never a global."""
        self._binding: service_pool.Binding | None = None
        self._owner_service = False
        if urllib.parse.urlsplit(self.base_url).scheme == "https":
            rows = self._pool.services()
            own = self._pool.own(self._identity)
            address = urllib.parse.urlsplit(self.base_url)
            own_address = urllib.parse.urlsplit(own.endpoint)
            try:
                loopback = ipaddress.ip_address(address.hostname or "").is_loopback
            except ValueError:
                loopback = False
            self._owner_service = bool(token and loopback and address.port == own_address.port
                                       and beacon is not None and beacon.cert == own.certificate)
            matching = [row for row in rows if (row.endpoint.rstrip("/") == self.base_url
                        or (self._owner_service and row == own))
                        and (beacon is None or row.certificate == beacon.cert)]
            if len(matching) != 1:
                raise PermissionError("This endpoint is not a current node-authorized compute service.")
            self._binding = matching[0]
            if not self._owner_service:
                self.token = self._pool.secret(self._binding.fingerprint, self._identity)

    @property
    def name(self) -> str:
        return self.beacon.name if self.beacon else self.base_url

    @property
    def fingerprint(self) -> str:
        """The certificate fingerprint of the node-authorized service this member reaches, or ``""``."""
        return self._binding.fingerprint if self._binding is not None else ""

    @property
    def pool(self) -> str:
        """The pool whose node authorized this member's service, or ``""``."""
        return self._binding.pool if self._binding is not None else ""

    @classmethod
    def from_binding(cls, row: service_pool.Binding, *, timeout: float = 60.0, pool: service_pool.Pool | None = None,
                     identity: tls.Identity | None = None) -> Member:
        """The member for one node-authorized service, with no health report asked for."""
        address = urllib.parse.urlsplit(row.endpoint)
        beacon = Beacon(name=row.name, host=address.hostname or "", port=address.port or 443,
                        machine=row.device, cert=row.certificate, instance=row.generation)
        return cls(row.endpoint, "", timeout=timeout, beacon=beacon, pool=pool, identity=identity)

    # -- discovery -------------------------------------------------------
    @classmethod
    def discover(cls, *, timeout: float = 60.0, pool: service_pool.Pool | None = None,
                 identity: tls.Identity | None = None) -> list[Member]:
        """Every HTTPS compute service other than ``identity``'s currently authorized by the node of ``pool`` (this device's by default)."""
        pool = pool or service_pool.default()
        rows = pool.services()
        own = (identity or tls.local()).fingerprint
        out = []
        for row in rows:
            if row.fingerprint == own or not row.answers:
                continue
            member = cls.from_binding(row, timeout=timeout, pool=pool, identity=identity)
            beacon = member.beacon
            report = member.health()
            beacon.device = report
            beacon.slots = int(report.get("slots") or 1)
            beacon.free = int(report.get("free", beacon.slots))
            beacon.busy = bool(report.get("busy"))
            beacon.queued = int(report.get("queued") or 0)
            out.append(member)
        return out

    @classmethod
    def find_one(cls, *, require: str = "", name: str = "", timeout: float = 60.0) -> Member:
        """The one member to use, or an error saying exactly why there isn't one."""
        members = cls.discover(timeout=timeout)
        if not members:
            raise DiscoveryError(
                "this pool has no other current compute service; check the node's pool members")
        pool = members
        if name:
            pool = [p for p in pool if p.beacon and p.beacon.name == name]
        if require:
            pool = [p for p in pool
                    if p.beacon and (p.beacon.device.get(require)
                                     or require in (p.beacon.device.get("backends") or []))]
        if not pool:
            seen = ", ".join(f"{p.name} {sorted(p.beacon.device.get('backends') or [])}"
                             for p in members if p.beacon)
            raise DiscoveryError(
                f"no member matches name={name!r} require={require!r}; found: {seen}")
        if len(pool) > 1:
            raise DiscoveryError(
                "several members match, name one: "
                + ", ".join(p.name for p in pool))
        return pool[0]

    # -- plumbing --------------------------------------------------------
    def check_current(self) -> None:
        """Refuse a replaced, removed or unavailable node service binding."""
        if self._binding is None:
            return
        with self._pool.snapshot():
            self._check_binding()

    def _check_binding(self) -> None:
        current = self._pool.authorize(self._binding.fingerprint)
        if current != self._binding:
            raise PermissionError("The selected compute service binding changed.")
        if self._owner_service:
            if current != self._pool.own(self._identity):
                raise PermissionError("The local compute service binding changed.")
            return
        secret = self._pool.secret(current.fingerprint, self._identity)
        if not hmac.compare_digest(secret, self.token):
            raise PermissionError("The local compute service binding changed.")

    def current_options(self, options: Options = DEFAULT_REQUEST) -> Options:
        """Options pinned to the two currently authorized service identities."""
        self.check_current()
        previous = options.guard
        def guard(url):
            self.check_current()
            if not url.startswith(self.base_url + "/"):
                raise PermissionError("Compute service requests cannot change endpoint.")
            return previous(url) if previous is not None else url
        context = options.tls_context
        if self._binding is not None:
            context = tls.pinned_context(self._binding.certificate, who=self._identity, context_type=tls.ExactContext)
            context.expected_der = bytes.fromhex(self._binding.cert)
        agent = {AGENT_HEADER: os.environ[AGENT_ENV]} if os.environ.get(AGENT_ENV) else {}
        return replace(options, headers={**options.headers, **agent}, token=self.token,
                       timeout=options.timeout or self.timeout, guard=guard,
                       tls_context=context, follow_redirects=False)

    def _request(self, method: str, path: str, *, data: bytes | None = None,
                 options: Options = DEFAULT_REQUEST) -> tuple[int, bytes, Any]:
        try:
            reply = request_bytes(f"{self.base_url}{path}", data=data, method=method,
                                  options=self.current_options(options))
        except ServerError as exc:
            raise _member_error(f"{method} {path}", exc) from None
        self.check_current()
        return reply.status, reply.body, reply.headers

    def _json(self, method: str, path: str, payload: Any = None) -> Any:
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        _, body, _ = self._request(method, path, data=data, options=Options(headers=headers, retry=READS if method == "GET" else ONCE, timeout=None))
        return json.loads(body or b"{}")

    # -- status ----------------------------------------------------------
    def health(self) -> dict:
        _, body, _ = self._request("GET", "/health", options=Options(timeout=10, retry=READS))
        return json.loads(body or b"{}")

    def members(self, group: str, rows: list[dict]) -> dict:
        """Give this member our record of a pool's devices and take back its own."""
        raise PermissionError("Pool membership is managed only by the Rust node.")

    # -- a model used from another device ---------------------------------
    def end_member_leases(self, device: str = "") -> list[dict]:
        """End the leases members hold on this device, or ``device``'s alone; for its owner."""
        return self._lease("/leases/end", {"device": device})["ended"]

    def lease_model(self, model: str) -> dict:
        """Hold the server of ``model`` on this member while it is used from here (`fleet.member_leases`)."""
        return self._lease("/leases", {"model": model})

    def renew_lease(self, lease: str) -> dict:
        return self._lease(f"/leases/{lease}/renew", {})

    def end_lease(self, lease: str) -> dict:
        return self._lease(f"/leases/{lease}/end", {})

    def inference(self, path: str, *, method: str, data: bytes | None, headers: dict[str, str], timeout: float) -> Any:
        """The open answer of this member's model server to one call on its ``/infer`` routes (``path`` with its query, from the slash
        after ``/infer``), for a caller that passes it on as it is generated."""
        options = self.current_options(Options(headers=headers, timeout=timeout, follow_redirects=False))
        return open_stream(f"{self.base_url}/infer{path}", data=data, method=method, options=options)

    def _lease(self, path: str, payload: dict) -> dict:
        _, body, _ = self._request("POST", path, data=json.dumps(payload).encode(),
                                   options=Options(headers={"Content-Type": "application/json"}, timeout=LEASE_CALL_S))
        return json.loads(body or b"{}")

    def availability(self, action: str = "", **fields: Any) -> dict:
        """Read or change when this member takes work."""
        if not action:
            return self._json("GET", "/availability")
        return self._json("POST", "/availability", {"action": action, **fields})

    def agent_runs(self, asked: dict) -> dict:
        """One question of a person of this device about the member's agent runs (`poolhouse.agent_devices`)."""
        return self._json("POST", "/agent-runs", asked)

    def models(self) -> list[dict]:
        """Model files this member holds."""
        return self._json("GET", "/models")["models"]

    def get_model(self, name: str, *, source: str = "") -> dict:
        """Have this member obtain a model, from the network or the internet."""
        return self._json("POST", "/models/get", {"name": name, "source": source})

    def jobs(self) -> list[dict]:
        return self._json("GET", "/jobs")["jobs"]

    def job(self, job_id: str) -> dict:
        return self._json("GET", f"/jobs/{job_id}")

    def log(self, job_id: str, tail: int = 200) -> str:
        return self._json("GET", f"/jobs/{job_id}/log?tail={tail}")["log"]

    def metrics(self, job_id: str, since: int = 0) -> tuple[list[dict], int]:
        out = self._json("GET", f"/jobs/{job_id}/metrics?since={since}")
        return out["metrics"], out["next"]

    # -- jobs ------------------------------------------------------------
    def submit(self, argv: list[str] | str, *, name: str = "") -> dict:
        """Run an allowed poolhouse command here (`fleet.commands`); anything else is refused."""
        return self._json("POST", "/jobs", {"argv": argv, "name": name})

    def stop(self, job_id: str) -> dict:
        return self._json("POST", f"/jobs/{job_id}/stop", {})

    def wait(self, job_id: str, *, poll_s: float = 20.0,
             on_metric: Callable[[dict], None] | None = None,
             timeout_s: float | None = None) -> dict:
        """Block until the job leaves the running/queued states."""
        since, deadline = 0, (time.time() + timeout_s) if timeout_s else None
        while True:
            job = self.job(job_id)
            if on_metric is not None:
                rows, since = self.metrics(job_id, since)
                for row in rows:
                    on_metric(row)
            if job["state"] not in ("queued", "running"):
                return job
            if deadline and time.time() > deadline:
                raise MemberError(f"job {job_id} still {job['state']} after timeout")
            time.sleep(poll_s)

    # -- speech ----------------------------------------------------------
    def speech(self) -> dict:
        """What this member can hear and say: every engine it has, and which it would use."""
        return self._json("GET", "/speech/providers")

    def transcribe(self, audio: Path | str | bytes, *, language: str | None = None,
                   provider: str | None = None, timeout: float = 600.0) -> Transcript:
        """Have this member turn audio into text, so a machine with no speech model can still
        transcribe. ``audio`` is a path or the bytes of an audio file."""
        from poolhouse.speech.protocols import Segment, Transcript

        data = audio if isinstance(audio, bytes) else Path(audio).expanduser().read_bytes()
        query = urllib.parse.urlencode(
            {k: v for k, v in (("language", language or ""), ("provider", provider or ""))
             if v})
        _, body, _ = self._request("POST", "/speech/transcribe" + (f"?{query}" if query else ""), data=data, options=Options(headers={"Content-Type": "audio/wav"}, timeout=timeout))
        got = json.loads(body or b"{}")
        return Transcript(
            text=str(got.get("text", "")),
            language=got.get("language"),
            duration_s=float(got.get("duration_s") or 0.0),
            segments=tuple(Segment(text=str(s.get("text", "")),
                                   start_s=float(s.get("start_s") or 0.0),
                                   end_s=float(s.get("end_s") or 0.0))
                           for s in got.get("segments") or ()),
            model=got.get("model"))

    # -- files -----------------------------------------------------------
    def push(self, local: Path | str, remote: str, *,
             on_progress: Callable[[int, int], None] | None = None) -> dict:
        """Upload, resuming from whatever the daemon already holds."""
        local = Path(local).expanduser()
        total = local.stat().st_size
        sent = 0
        digest = hashlib.sha256()
        with local.open("rb") as fh:
            while True:
                chunk = fh.read(CHUNK)
                if not chunk and total:
                    break
                digest.update(chunk)
                last = fh.tell() >= total
                headers = {"X-Poolhouse-Complete": "1" if last else "0"}
                if chunk:
                    headers["Content-Range"] = f"bytes {sent}-{sent+len(chunk)-1}/{total}"
                if last:
                    headers[DIGEST_HEADER] = digest.hexdigest()
                _, body, _ = self._request("PUT", f"/files/{remote}", data=chunk, options=Options(headers=headers, timeout=300))
                sent += len(chunk)
                if on_progress:
                    on_progress(sent, total)
                if not chunk:
                    break
        return json.loads(body or b"{}")

    def pull(self, remote: str, local: Path | str, *,
             on_progress: Callable[[int, int], None] | None = None,
             timeout: float = 600.0, route: str = "/files/") -> Path:
        """Download, resuming a partial file rather than restarting it."""
        local = Path(local).expanduser()
        local.parent.mkdir(parents=True, exist_ok=True)
        partial = local.with_suffix(local.suffix + ".part")
        start = partial.stat().st_size if partial.exists() else 0

        try:
            resp = open_stream(f"{self.base_url}{route}{remote}", method="GET", options=self.current_options(Options(headers={"Range": f"bytes={start}-"} if start else {}, timeout=timeout)))
        except ServerError as exc:
            if exc.status == 416:
                size = range_total(exc.headers.get("Content-Range", ""))
                if size is not None and start == size:
                    self.check_current()
                    promote(partial, local)
                    return local
                raise MemberError(
                    f"{partial} is {start} bytes but the remote file is "
                    f"{size}; delete it and pull again") from None
            raise _member_error(f"GET {route}{remote}", exc) from None

        with resp:
            want = (resp.headers.get(DIGEST_HEADER) or "").strip().lower()
            expected = resp.headers.get("Content-Length")
            total = start + int(expected) if expected is not None else None
            done = start
            with partial.open("ab" if start else "wb") as fh:
                while True:
                    self.check_current()
                    buf = resp.read(CHUNK)
                    self.check_current()
                    if not buf:
                        break
                    fh.write(buf)
                    done += len(buf)
                    if on_progress:
                        on_progress(done, total if total is not None else done)
        got = partial.stat().st_size
        if total is not None and got != total:
            raise MemberError(
                f"{remote}: got {got} of {total} bytes; left {partial.name} "
                "in place to resume from")
        if want:
            actual = sha256_file(partial)
            if not hmac.compare_digest(actual, want):
                partial.unlink(missing_ok=True)
                raise MemberError(
                    f"{remote}: checksum mismatch (expected {want[:16]}..., "
                    f"got {actual[:16]}...); discarded the download")
        self.check_current()
        promote(partial, local)
        return local

