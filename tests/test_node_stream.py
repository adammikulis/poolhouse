"""The stream a member call rides on: this device's end of a connection to its node, on a Unix socket and on a Windows named pipe, with the
daemon's HTTP handler and the caller's client on it. The node here is a stand-in that takes two connections and copies between them."""

from __future__ import annotations

import contextlib
import http.client
import shutil
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from poolhouse import node_health, node_http, node_stream, win32
from poolhouse.platform import is_windows

PIECE = 64 * 1024


class _UnixEnd:
    def __init__(self, state: Path, backlog: int) -> None:
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(node_health.socket_path(state)))
        self.listener.listen(backlog)
        self.listener.settimeout(0.05)

    def accept(self) -> node_stream.Stream | None:
        try:
            return node_stream.over_socket(self.listener.accept()[0])
        except TimeoutError:
            return None

    def close(self) -> None:
        self.listener.close()


class _PipeEnd:
    """A named pipe as the node serves it: byte mode, overlapped, one instance waiting at a time."""

    def __init__(self, state: Path, backlog: int) -> None:
        self.name = node_health.pipe_name(state)
        self.handle, self.event, self.at = self._instance()

    def _instance(self):
        import ctypes
        from ctypes import wintypes

        k = win32._k32()
        k.CreateNamedPipeW.restype = wintypes.HANDLE
        k.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR] + [wintypes.DWORD] * 6 + [ctypes.c_void_p]
        k.ConnectNamedPipe.restype, k.ConnectNamedPipe.argtypes = wintypes.BOOL, [wintypes.HANDLE, ctypes.c_void_p]
        duplex_overlapped, reject_remote, unlimited = 3 | win32.FILE_FLAG_OVERLAPPED, 8, 255
        handle = k.CreateNamedPipeW(self.name, duplex_overlapped, reject_remote, unlimited, PIECE, PIECE, 0, None)
        assert handle not in win32.INVALID_HANDLES, ctypes.get_last_error()
        event = k.CreateEventW(None, True, False, None)
        at = win32._overlapped_type()(event=event)
        if not k.ConnectNamedPipe(handle, ctypes.byref(at)):
            code = ctypes.get_last_error()
            if code == 535:  # ERROR_PIPE_CONNECTED: a client got in first
                k.SetEvent(event)
            else:
                assert code == win32.ERROR_IO_PENDING, code
        return handle, event, at

    def accept(self) -> node_stream.Stream | None:
        k = win32._k32()
        if k.WaitForSingleObject(self.event, 50) != win32.WAIT_OBJECT_0:
            return None
        connected = self.handle
        k.CloseHandle(self.event)
        self.handle, self.event, self.at = self._instance()
        return node_stream.Stream(win32.OverlappedPipe(connected))

    def close(self) -> None:
        import ctypes
        from ctypes import wintypes

        k = win32._k32()
        k.CancelIoEx(self.handle, ctypes.byref(self.at))
        k.GetOverlappedResult(self.handle, ctypes.byref(self.at), ctypes.byref(wintypes.DWORD()), True)
        k.CloseHandle(self.handle)
        k.CloseHandle(self.event)


class Node:
    """What the node does with a call and no more: a daemon's connection and a caller's, copied between until either side ends."""

    def __init__(self, state: Path, backlog: int = 8) -> None:
        self.state = state
        self.end = (_PipeEnd if is_windows() else _UnixEnd)(state, backlog)
        self.held: list[node_stream.Stream] = []

    def accept(self, within: float = 10.0) -> node_stream.Stream:
        until = time.monotonic() + within
        while time.monotonic() < until:
            if (got := self.end.accept()) is not None:
                self.held.append(got)
                return got
        raise AssertionError("nothing connected to the node")

    def ends(self, **options) -> tuple[tuple[node_stream.Stream, node_stream.Stream], tuple[node_stream.Stream, node_stream.Stream]]:
        """``(daemon, caller)``, each as ``(the process's end, the node's end)``, connected and not yet joined."""
        pairs = []
        for _side in ("daemon", "caller"):
            mine = node_stream.connect(self.state, **options)
            pairs.append((mine, self.accept()))
        return pairs[0], pairs[1]

    def call(self, handler: type, **options) -> tuple[node_stream.Stream, node_stream.Stream]:
        """``(caller, daemon)`` with the daemon answering with ``handler``, joined through this node."""
        (daemon, daemon_side), (caller, caller_side) = self.ends(**options)
        threading.Thread(target=node_http.serve, args=(daemon, handler, None), daemon=True).start()
        self.join(daemon_side, caller_side)
        return caller, daemon

    def join(self, one: node_stream.Stream, other: node_stream.Stream) -> None:
        def copy(source: node_stream.Stream, target: node_stream.Stream) -> None:
            buffer = bytearray(PIECE)
            while count := source.recv_into(buffer):
                try:
                    target.sendall(memoryview(buffer)[:count])
                except OSError:
                    return  # that side stopped reading: the other direction drains what it had sent
            source.close()
            target.close()

        for source, target in ((one, other), (other, one)):
            threading.Thread(target=copy, args=(source, target), daemon=True).start()

    def cut(self) -> None:
        for stream in self.held:
            stream.close()

    def close(self) -> None:
        self.cut()
        self.end.close()


@pytest.fixture
def node():
    state = Path(tempfile.mkdtemp(prefix="ns"))
    stand_in = Node(state)
    try:
        yield stand_in
    finally:
        stand_in.close()
        shutil.rmtree(state, ignore_errors=True)


class Handler(node_http.Served, BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass


def test_a_request_and_a_streamed_reply_cross_the_node_whole(node):
    sent = bytes(range(256)) * 4096

    class Echo(Handler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for start in range(0, len(body), PIECE):
                self.wfile.write(body[start:start + PIECE])
                self.wfile.flush()

    caller, _daemon = node.call(Echo)
    reply = node_http.request(caller, "POST", "/infer/v1/chat/completions", body=sent)
    assert reply.status == 200 and reply.chunked and reply.read() == sent


def test_a_reply_with_a_length_keeps_it(node):
    class Sized(Handler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"whole")

    caller, _daemon = node.call(Sized)
    reply = node_http.request(caller, "GET", "/health")
    assert (reply.chunked, reply.length, reply.read()) == (False, 5, b"whole")


@pytest.mark.parametrize("how", ["the node cuts it", "the handler fails", "the handler times out"])
def test_a_reply_that_did_not_finish_raises_instead_of_reading_as_whole(node, how):
    wrote, held = threading.Event(), threading.Event()

    class Part(Handler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"the first part")
            wrote.set()
            if how == "the handler times out":
                raise TimeoutError("the model server went quiet")
            if how == "the handler fails":
                raise RuntimeError("the handler broke part way")
            held.wait(10)

        def handle(self) -> None:
            with contextlib.suppress(RuntimeError):
                super().handle()

    caller, _daemon = node.call(Part)
    reply = node_http.request(caller, "GET", "/jobs/1/log")
    assert wrote.wait(10)
    if how == "the node cuts it":
        assert reply.read(14) == b"the first part"
        node.cut()
    with pytest.raises(http.client.IncompleteRead):
        reply.read()
    held.set()


def test_a_caller_that_leaves_is_seen_by_a_daemon_with_nothing_to_write(node):
    reading, left = threading.Event(), threading.Event()

    class Silent(Handler):
        def do_GET(self) -> None:
            reading.set()
            until = time.monotonic() + 10
            while time.monotonic() < until and not self.connection.gone():
                time.sleep(0.02)
            if self.connection.gone():
                left.set()

    caller, _daemon = node.call(Silent)
    caller.sendall(b"GET /infer/v1/completions HTTP/1.1\r\nHost: member\r\n\r\n")
    assert reading.wait(10) and not left.wait(0.3), "the daemon saw a caller leave that had not"
    caller.close()
    assert left.wait(5), "the daemon never saw the caller leave"


def test_a_read_blocked_on_a_silent_reply_is_cancelled_from_another_thread(node):
    held = threading.Event()

    class Quiet(Handler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"first")
            held.wait(20)

    caller, _daemon = node.call(Quiet)
    reply = node_http.request(caller, "GET", "/infer/v1/completions")
    assert reply.read(5) == b"first"
    threading.Timer(0.3, caller.cancel).start()
    began = time.monotonic()
    with pytest.raises(http.client.IncompleteRead):
        reply.read()
    assert time.monotonic() - began < 5
    held.set()


def test_a_write_to_a_reader_that_stopped_gives_up(node):
    (daemon, _node_end), _caller = node.ends(stall=0.5)
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        daemon.sendall(bytes(32 * 1024 * 1024))
    assert time.monotonic() - began < 10


def test_one_thread_writes_while_another_reads(node):
    """Both directions at once: on a pipe opened without overlapping, the pending read holds up the write and this ends in a timeout."""
    (daemon, daemon_side), _caller = node.ends()
    sent = bytes(range(256)) * 16384

    def echo() -> None:
        buffer = bytearray(PIECE)
        while count := daemon_side.recv_into(buffer):
            daemon_side.sendall(memoryview(buffer)[:count])

    threading.Thread(target=echo, daemon=True).start()
    daemon.settimeout(10)
    got = bytearray()

    def read() -> None:
        while len(got) < len(sent) and (more := daemon.recv(PIECE)):
            got.extend(more)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    time.sleep(0.2)  # the read is in flight before anything is written
    daemon.sendall(sent)
    reader.join(20)
    assert not reader.is_alive() and bytes(got) == sent


def test_connections_at_once_all_get_through_a_busy_node():
    state = Path(tempfile.mkdtemp(prefix="ns"))
    busy, opened, failed = Node(state, backlog=1), [], []
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            if (got := busy.end.accept()) is not None:
                busy.held.append(got)
                time.sleep(0.02)

    def connect() -> None:
        try:
            opened.append(node_stream.connect(state, timeout=20))
        except OSError as exc:
            failed.append(exc)

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    try:
        callers = [threading.Thread(target=connect, daemon=True) for _ in range(24)]
        for one in callers:
            one.start()
        for one in callers:
            one.join(30)
        assert not failed and len(opened) == 24, failed[:3]
    finally:
        stop.set()
        server.join(5)
        for stream in opened:
            stream.close()
        busy.close()
        shutil.rmtree(state, ignore_errors=True)
