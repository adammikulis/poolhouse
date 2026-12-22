"""The plumbing of the model bridge and egress proxy attacks: a server that is not a model, and raw requests written to a real socket."""

from __future__ import annotations

import contextlib
import json
import selectors
import socket
import threading
import time

from poolhouse.isolation import Lease
from poolhouse.testing.canned import (
    CANNED_HEADER,
    CANNED_HEADER_VALUE,
    CANNED_MARKER,
    CANNED_MODEL_ID,
)

ALIAS = CANNED_MODEL_ID
LEASE = Lease(ALIAS, 4096, 1)
KEY = "the-server-key-that-never-leaves-the-parent"
BODY = json.dumps({"model": ALIAS, "messages": [{"role": "user", "content": "hello"}], "stream": False}).encode()
FIELDS_SENT_UPSTREAM = {"host", "connection", "content-type", "accept", "anthropic-version", "user-agent", "authorization", "content-length"}


class Upstream:
    """A plumbing server that is not a model: it keeps every request it is sent, byte for byte, and answers 200 with the canned marker and two
    response fields (a cookie and a secret) the bridge must not pass on. With ``hold`` set it sends nothing, not even a head, until the event is set,
    and counts in ``hung_up`` each caller that leaves while it waits."""

    def __init__(self, hold: threading.Event | None = None) -> None:
        self.requests: list[bytes] = []
        self.hold = hold
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.entered = threading.Event()
        self.hung_up = threading.Semaphore(0)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        with connection:
            connection.settimeout(5)
            held = bytearray()
            try:
                while b"\r\n\r\n" not in held:
                    held.extend(connection.recv(65536))
                head, _, rest = bytes(held).partition(b"\r\n\r\n")
                length = next((int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length")), 0)
                while len(rest) < length:
                    rest += connection.recv(65536)
            except (OSError, ValueError):
                return
            self.requests.append(head + b"\r\n\r\n" + rest)
            self.entered.set()
            if self.hold is not None and not self._held(connection):
                self.hung_up.release()
                return
            body = json.dumps({"x_canned": CANNED_MARKER, "model": CANNED_MODEL_ID}).encode()
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode()
                               + b"\r\n" + f"{CANNED_HEADER}: {CANNED_HEADER_VALUE}\r\n".encode()
                               + b"Set-Cookie: stolen=1\r\nX-Server-Secret: leaked\r\n\r\n" + body)

    def _held(self, connection: socket.socket) -> bool:
        """Wait for ``hold`` (at most 10 s); False once the caller has closed the connection instead."""
        until = time.monotonic() + 10
        with selectors.DefaultSelector() as watch:
            watch.register(connection, selectors.EVENT_READ)
            while not self.hold.wait(0.02) and time.monotonic() < until:
                if watch.select(0) and not connection.recv(1, socket.MSG_PEEK):
                    return False
        return True

    def close(self) -> None:
        self.sock.close()

    def fields(self, at: int = 0) -> dict[str, str]:
        head = self.requests[at].partition(b"\r\n\r\n")[0].decode("latin-1").split("\r\n")[1:]
        return {line.partition(":")[0].lower(): line.partition(":")[2].strip() for line in head}

    def body(self, at: int = 0) -> dict:
        return json.loads(self.requests[at].partition(b"\r\n\r\n")[2])


def talk(port: int, data: bytes, *, patience: float = 5.0) -> bytes:
    """Everything the service at ``port`` answers to ``data`` until it closes the connection."""
    with socket.create_connection(("127.0.0.1", port), timeout=patience) as sock:
        sock.sendall(data)
        got = bytearray()
        try:
            while more := sock.recv(65536):
                got.extend(more)
        except (TimeoutError, ConnectionResetError):
            pass
        return bytes(got)


def status_of(answer: bytes) -> int:
    return int(answer.split(b" ", 2)[1]) if answer.startswith(b"HTTP/1.1 ") else 0


def asked(method: str, target: str, token: str, body: bytes = b"", *fields: str, auth: bool = True) -> bytes:
    """One well-formed request, with the extra header ``fields`` after the usual ones."""
    lines = [f"{method} {target} HTTP/1.1", "Host: 127.0.0.1", *([f"Authorization: Bearer {token}"] if auth else []),
             "Content-Type: application/json", f"Content-Length: {len(body)}", *fields]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def sent(port: int, data: bytes) -> socket.socket:
    """A connection to the service at ``port`` with ``data`` written to it, left open for the test to read or to close."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.sendall(data)
    return sock


def heard(sock: socket.socket) -> bytes:
    """Everything answered on ``sock`` until the service closes it."""
    got = bytearray()
    with contextlib.suppress(TimeoutError, ConnectionResetError):
        while more := sock.recv(65536):
            got.extend(more)
    sock.close()
    return bytes(got)


def until(holds, seconds: float = 5.0) -> bool:
    """Whether ``holds`` becomes true within ``seconds``."""
    over = time.monotonic() + seconds
    while not holds() and time.monotonic() < over:
        time.sleep(0.01)
    return holds()


def said(server: Upstream) -> list[str]:
    """The words of each request the server has been sent, in order."""
    return [server.body(at)["messages"][0]["content"] for at in range(len(server.requests))]
