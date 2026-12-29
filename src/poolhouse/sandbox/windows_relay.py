"""The box's end of the one connection a closed Windows box has out: a port of its own loopback carried over a named pipe the launcher serves.

    python -I windows_relay.py PORT PIPE

A closed box reaches no loopback but its own, so this runs inside it (`sandbox.windows_start`), listens on 127.0.0.1:PORT, says ``ready`` on
standard output and gives each connection a connection of the pipe, which the launcher carries to the one server it was made for. Neither end names a
destination in the bytes it copies.
 Standard library only: it runs as a file in a box that reads nothing of the library.
"""

from __future__ import annotations

import contextlib
import ctypes
import socket
import sys
import threading
from ctypes import wintypes
from typing import ClassVar

CHUNK = 65536
RIGHTS = 0x12019B
"""Read, write and wait on a pipe (`pipe_serving.CLIENT_RIGHTS`)."""


class Overlapped(ctypes.Structure):
    _fields_: ClassVar = [("internal", ctypes.c_void_p), ("high", ctypes.c_void_p), ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD),
                ("event", wintypes.HANDLE)]


class Pipe:
    """A client end whose read and write run at once: each has its own event."""

    def __init__(self, name: str) -> None:
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = self.kernel.CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        # overlapped; SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
        while (handle := create(name, RIGHTS, 0, None, 3, 0x40000000 | 0x00100000 | 0x00010000, None)) == wintypes.HANDLE(-1).value:
            if ctypes.get_last_error() != 231 or not self.kernel.WaitNamedPipeW(name, 5000):   # ERROR_PIPE_BUSY
                raise OSError(f"the relay's pipe could not be opened (Windows error {ctypes.get_last_error()})")
        self.handle = wintypes.HANDLE(handle)

    def _run(self, call, buffer, size: int) -> int:
        self.kernel.CreateEventW.restype = wintypes.HANDLE
        pending = Overlapped(event=self.kernel.CreateEventW(None, True, False, None))
        done = wintypes.DWORD()
        try:
            if not call(self.handle, buffer, size, None, ctypes.byref(pending)) and ctypes.get_last_error() != 997:   # ERROR_IO_PENDING
                return 0
            if not self.kernel.GetOverlappedResult(self.handle, ctypes.byref(pending), ctypes.byref(done), True):
                return 0
            return done.value
        finally:
            self.kernel.CloseHandle(wintypes.HANDLE(pending.event))

    def read(self) -> bytes:
        buffer = ctypes.create_string_buffer(CHUNK)
        got = self._run(self.kernel.ReadFile, buffer, CHUNK)   # first: `buffer.raw` is a copy of what the buffer holds when it is read
        return buffer.raw[:got]

    def write(self, data: bytes) -> bool:
        while data:
            sent = self._run(self.kernel.WriteFile, ctypes.create_string_buffer(data, len(data)), len(data))
            if not sent:
                return False
            data = data[sent:]
        return True

    def close(self) -> None:
        self.kernel.CancelIoEx(self.handle, None)
        self.kernel.CloseHandle(self.handle)


def carry(near: socket.socket, name: str) -> None:
    try:
        far = Pipe(name)
    except OSError:
        near.close()
        return

    def back() -> None:
        while data := far.read():
            try:
                near.sendall(data)
            except OSError:
                break
        with_socket_closed(near)

    reader = threading.Thread(target=back, daemon=True)
    reader.start()
    try:
        while data := near.recv(CHUNK):
            if not far.write(data):
                break
    except OSError:
        pass
    reader.join()   # a client that only stopped sending still reads its answer
    far.close()
    near.close()


def with_socket_closed(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def listen(argv: list[str]) -> int:
    """Serve until the box ends: ``argv`` is the port of the box's loopback and the pipe it is carried to."""
    port, name = int(argv[0]), argv[1]
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", port))
    listener.listen(64)
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    while True:
        near, _ = listener.accept()
        threading.Thread(target=carry, args=(near, name), daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(listen(sys.argv[1:]))
