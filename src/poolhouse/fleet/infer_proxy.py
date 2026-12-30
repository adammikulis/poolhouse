"""The inference proxy of the compute daemon: ``/infer/*`` passed on to a model server on this machine's loopback, and nothing else of it."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext
from typing import Any

from poolhouse import gate, serverkeys
from poolhouse.http import _open
from poolhouse.media import inline

from . import member_scope, member_view

__all__ = ["INFER_CHUNK", "INFER_TIMEOUT", "PROXY_CALLS", "PROXY_READS", "InferProxy"]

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


def _no_fetch(url: str) -> tuple[str, bytes]:
    raise ValueError("a guest sends pictures, sound and files inside the call, not as a link")


class InferProxy:
    """The ``/infer`` routes of the daemon's request handler; ``_serving`` is the daemon's `fleet.serving.Serving`, None for none."""

    _serving: Any = None

    def _proxy(self, body: bytes | None) -> bool:
        """Forward /infer/* to a model server on this machine's loopback.

        The model server stays on 127.0.0.1. This route is the only LAN-exposed
        one, and it already requires the bearer token.
        """
        if self._serving is None or not (self.path == "/infer" or self.path.startswith(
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
        port = self._serving.port_for(model)
        if port is None:
            self._send(503, {"error": "no model server is running on this machine"})
            return True
        kind = self.headers.get("Content-Type", "")   # the one the body is read by is the one the server is sent
        if self.command not in ("GET", "HEAD"):
            if self._requester() and len(self.headers.get_all("Content-Type") or ()) > 1:
                self._send(400, {"error": "name one Content-Type"})
                return True
            opened = self._call_opened(parsed.path, kind, body)
            if opened is None:
                return True
            body, kind = opened

        upstream = urllib.request.Request(
            f"http://127.0.0.1:{port}{rest}", data=body or None, method=self.command)
        if leased := serverkeys.for_url(upstream.full_url):
            upstream.add_header("Authorization", f"Bearer {leased}")
        for name, value in self.headers.items():
            if name.lower() in ("authorization", "host", "content-length", "content-type",
                                "connection", "x-poolhouse-ui", "accept-encoding", "transfer-encoding", "content-encoding"):
                continue
            upstream.add_header(name, value)
        if kind:
            upstream.add_header("Content-Type", kind)
        if body:
            upstream.add_header("Content-Length", str(len(body)))

        where = f"http://127.0.0.1:{port}{rest}"
        try:
            with gate.turn(where) if gate.is_generation(where) else nullcontext():
                return self._forward(upstream)
        except gate.QueueTimeout as exc:
            self._send(429, {"error": str(exc)})
            return True

    def _call_opened(self, path: str, kind: str, body: bytes | None) -> tuple[bytes | None, str] | None:
        """The body and type a model call is passed on with, or None once a refusal has been sent."""
        try:
            if self._guest:   # its pictures are inside the call: nothing is fetched from the internet for a guest
                body = member_view.call_body(path, kind, body or b"", _no_fetch)
                if field := member_scope.refused_field(json.loads(body)):
                    member_scope.record(self._member, self.command, self.path)
                    self._send(403, {"error": f"a guest's model call does not set {field}: {member_scope.GUEST_REFUSAL}"})
                    return None
            elif self._requester():   # another device's call: each public link is fetched into it first
                body = member_view.call_body(path, kind, body or b"")
            if body:   # every body, the owner's too, is one JSON document whose media is its own bytes (`media.inline`)
                body = inline.relayed(body, path, kind)
                kind = inline.forwarded_type(path, kind)
        except inline.Busy as exc:
            self._send(429, {"error": str(exc)}, headers={"Retry-After": "2"})
            return None
        except ValueError as exc:   # `inline.Refused` is one
            self._send(400, {"error": str(exc)})
            return None
        return body, kind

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

