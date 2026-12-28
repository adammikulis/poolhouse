"""HTTP over a `node_stream.Stream`: one request on one stream, and a reply that says where it ends, so one cut off on the way raises instead
of reading as whole (docs/design-member-calls.md). No address and no network: the stream goes to this device's own node."""

from __future__ import annotations

import http.client
import http.server
import io
import socketserver
from typing import Any

from poolhouse.node_stream import Stream

__all__ = ["Served", "request", "serve"]


class _Connection(http.client.HTTPConnection):
    auto_open = 0  # the stream is the one connection: a closed one is never dialed again

    def __init__(self, stream: Stream) -> None:
        super().__init__("member")
        self.sock = stream  # type: ignore[assignment]


def request(stream: Stream, method: str, path: str, *, body: Any = None, headers: dict[str, str] | None = None) -> http.client.HTTPResponse:
    """The reply to one request sent on ``stream``. A reply without a length or chunks raises `http.client.HTTPException`, as reading a
    reply cut short does."""
    connection = _Connection(stream)
    connection.request(method, path, body=body, headers={**(headers or {}), "Connection": "close"})
    reply = connection.getresponse()
    if reply.length is None and not reply.chunked:
        reply.close()
        raise http.client.HTTPException("the reply does not say where it ends")
    return reply


class _Chunks(io.BufferedIOBase):
    """Each write as one chunk of a chunked reply."""

    def __init__(self, out: Any) -> None:
        super().__init__()
        self.out = out

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        size = memoryview(data).nbytes
        if size:
            self.out.write(b"%x\r\n%s\r\n" % (size, bytes(data)))
        return size

    def flush(self) -> None:
        self.out.flush()


class Served:
    """A `BaseHTTPRequestHandler` mixin, named before it, for the one request on a node stream: a reply without a `Content-Length` goes in
    chunks, and the last chunk is sent only when the handler's method returned."""

    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        socketserver.StreamRequestHandler.setup(self)  # type: ignore[arg-type]  # no TLS hello is looked for on a node stream

    def parse_request(self) -> bool:
        parsed = super().parse_request()  # type: ignore[misc]
        method = getattr(self, f"do_{self.command}", None) if parsed else None
        if method is not None:
            def whole() -> None:
                method()
                self._whole = True

            setattr(self, f"do_{self.command}", whole)
        return bool(parsed)

    def send_response_only(self, code: int, message: str | None = None) -> None:
        self._status = int(code)
        super().send_response_only(code, message)  # type: ignore[misc]

    def send_header(self, keyword: str, value: str) -> None:
        if keyword.lower() in ("content-length", "transfer-encoding"):
            self._framed = True
        super().send_header(keyword, value)  # type: ignore[misc]

    def end_headers(self) -> None:
        status = getattr(self, "_status", 200)
        chunked = not self._framed and self.command != "HEAD" and status >= 200 and status not in (204, 304)
        if chunked:
            super().send_header("Transfer-Encoding", "chunked")  # type: ignore[misc]
        if status >= 200:
            super().send_header("Connection", "close")  # type: ignore[misc]
        super().end_headers()  # type: ignore[misc]
        if chunked:
            self._plain, self.wfile = self.wfile, _Chunks(self.wfile)

    def handle_one_request(self) -> None:
        self._framed, self._whole, self._plain = False, False, None
        try:
            super().handle_one_request()  # type: ignore[misc]
            if self._plain is not None and self._whole:
                self._plain.write(b"0\r\n\r\n")
                self._plain.flush()
        finally:
            if self._plain is not None:
                self.wfile, self._plain = self._plain, None
            self.close_connection = True


def serve(stream: Stream, handler: type[http.server.BaseHTTPRequestHandler], server: Any, address: tuple[str, int] = ("member", 0)) -> None:
    """Answer the one request on ``stream`` with ``handler`` (a `Served` one), then close the stream."""
    try:
        handler(stream, address, server)  # type: ignore[arg-type]
    finally:
        stream.close()
