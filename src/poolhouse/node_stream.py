"""One stream to this device's node, carrying bytes both ways at once: a Unix socket, or on Windows a named pipe opened overlapped.

One thread may write while another reads, `Stream.cancel` ends both from any thread, and nothing half-closes: the end of either side is the
end of the stream, on every system (docs/design-member-calls.md). `Stream` has what `http.client` and `socketserver` ask of a socket.
"""

from __future__ import annotations

import contextlib
import io
import select
import socket
import time
from pathlib import Path
from typing import Any

from poolhouse import node_health, win32
from poolhouse.platform import is_windows

__all__ = ["STALL_S", "Stream", "connect", "over_socket"]

STALL_S = 120.0
"""How long one piece of a write may wait before the stream is given up: a reader that stopped, not one that is slow."""
_PIECE = 64 * 1024


class _Socket:
    """A Unix socket as `win32.OverlappedPipe` is: the same reads, writes, `cancel` and `gone`."""

    def __init__(self, sock: socket.socket) -> None:
        sock.setblocking(False)
        self._sock = sock

    def _wait(self, events: int, timeout: float | None) -> None:
        if self._sock.fileno() < 0:
            return  # closed meanwhile: the next read or write says so
        poll = select.poll()
        poll.register(self._sock, events)
        if not poll.poll(None if timeout is None else timeout * 1000):
            raise TimeoutError("the node's socket moved nothing in time")

    def read(self, view: memoryview, timeout: float | None) -> int:
        while True:
            try:
                return self._sock.recv_into(view)
            except BlockingIOError:
                self._wait(select.POLLIN, timeout)
            except OSError:
                return 0

    def write(self, view: memoryview, timeout: float | None) -> int:
        while True:
            try:
                return self._sock.send(view)
            except BlockingIOError:
                self._wait(select.POLLOUT, timeout)
            except OSError as exc:
                raise BrokenPipeError("the other end of the socket closed") from exc

    def gone(self) -> bool:
        try:
            return not self._sock.recv(1, socket.MSG_PEEK)
        except BlockingIOError:
            return False
        except OSError:
            return True

    def cancel(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self.cancel()
        self._sock.close()


class Stream:
    """A stream to the node. `close` is a socket's: it waits for the files `makefile` gave out; `cancel` does not wait."""

    def __init__(self, end: Any, *, stall: float = STALL_S) -> None:
        self._end = end
        self._stall = stall
        self._timeout: float | None = None
        self._files = 0
        self._open = True

    def recv_into(self, buffer: Any) -> int:
        """Bytes read into ``buffer``: 0 once the other side closed or this one was cancelled."""
        return self._end.read(memoryview(buffer).cast("B"), self._timeout)

    def recv(self, count: int) -> bytes:
        buffer = bytearray(count)
        return bytes(buffer[:self.recv_into(buffer)])

    def sendall(self, data: Any) -> None:
        view = memoryview(data).cast("B")
        while view:
            view = view[self._end.write(view[:_PIECE], self._timeout or self._stall):]

    def makefile(self, mode: str = "rb", buffering: int | None = None) -> Any:
        if "w" in mode:
            raise ValueError("a node stream is written with sendall")
        self._files += 1
        raw = _Reading(self)
        return raw if buffering == 0 else io.BufferedReader(raw, buffering if buffering and buffering > 0 else io.DEFAULT_BUFFER_SIZE)

    def settimeout(self, timeout: float | None) -> None:
        self._timeout = timeout

    def gettimeout(self) -> float | None:
        return self._timeout

    def gone(self) -> bool:
        """Whether the other side has closed. Nothing is read, so a daemon with nothing to write can watch for a cancel."""
        return self._end.gone()

    def cancel(self) -> None:
        """End the stream now, from any thread: a blocked read returns, a blocked write raises."""
        self._end.cancel()

    def shutdown(self, _how: int = socket.SHUT_RDWR) -> None:
        self.cancel()

    def close(self) -> None:
        self._open = False
        if not self._files:
            self._end.close()

    def file_closed(self) -> None:
        """One of the files `makefile` gave out has closed."""
        self._files -= 1
        if not self._open and not self._files:
            self._end.close()

    def __enter__(self) -> Stream:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class _Reading(io.RawIOBase):
    """The read side of a `Stream` as a file."""

    def __init__(self, stream: Stream) -> None:
        super().__init__()
        self._stream = stream

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        return self._stream.recv_into(buffer)

    def close(self) -> None:
        if not self.closed:
            super().close()
            self._stream.file_closed()


def over_socket(sock: socket.socket, *, stall: float = STALL_S) -> Stream:
    """A connected Unix socket as a `Stream`."""
    return Stream(_Socket(sock), stall=stall)


def connect(state: Path, *, timeout: float = 10.0, stall: float = STALL_S) -> Stream:
    """A new connection to the node whose state is ``state``, retried for ``timeout`` while it takes no more."""
    if is_windows():
        return Stream(win32.open_overlapped_pipe(node_health.pipe_name(state), timeout), stall=stall)
    until, path = time.monotonic() + timeout, str(node_health.socket_path(state))
    while True:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(path)
        except (BlockingIOError, ConnectionRefusedError):
            sock.close()
            if time.monotonic() > until:
                raise
            time.sleep(0.02)
        except OSError:
            sock.close()
            raise
        else:
            return over_socket(sock, stall=stall)
