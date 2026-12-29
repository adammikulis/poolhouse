"""`serving.Server` for a Windows named pipe: the session bridge's channel where there is no Unix socket.

The pipe's grants name this account and the box of the launch and nothing else, it takes no connection from another computer, its name is random and
made only if nothing has it, and each connection is admitted by the process the system says is at its other end. A connection has the three calls of
a socket a handler makes: ``settimeout``, ``recv`` and ``sendall``.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable

from poolhouse.isolation.serving import IDLE_SECONDS, connection_bound

__all__ = ["CLIENT_RIGHTS", "PipeConnection", "PipeServer"]

CLIENT_RIGHTS = 0x12019B
"""Read, write and wait, and never ``FILE_CREATE_PIPE_INSTANCE`` (0x4): a client makes no instance of the pipe to answer on."""
SERVER_RIGHTS = 0x1F01FF
CHUNK = 65536


class PipeConnection:
    """One connected instance of the pipe, read and written with a bound on each wait; ``stop`` ends every wait."""

    def __init__(self, handle: object, stop: object, idle: float) -> None:
        self.handle, self.stop, self.idle = handle, stop, idle

    def settimeout(self, seconds: float) -> None:
        self.idle = seconds

    def close(self) -> None:
        """End the connection, a read or write another thread waits in among it."""
        import ctypes
        from ctypes import wintypes

        ctypes.WinDLL("kernel32").CancelIoEx(wintypes.HANDLE(int(self.handle)), None)
        self.handle.Close()

    def _finish(self, overlapped: object, hr: int) -> int:
        """Wait for the operation of ``overlapped``; its byte count, or `OSError` when it is not done within the bound or the server stops."""
        import win32event
        import win32file

        if hr == 997:   # ERROR_IO_PENDING
            first = win32event.WaitForMultipleObjects([overlapped.hEvent, self.stop], False, int(self.idle * 1000))
            if first != win32event.WAIT_OBJECT_0:
                win32file.CancelIo(self.handle)
                with contextlib.suppress(Exception):
                    win32file.GetOverlappedResult(self.handle, overlapped, True)
                raise OSError("the pipe's other end was silent or the server stopped")
        return win32file.GetOverlappedResult(self.handle, overlapped, True)

    def recv(self, size: int) -> bytes:
        import pywintypes
        import win32file

        overlapped = _overlapped()
        buffer = win32file.AllocateReadBuffer(min(size, CHUNK))
        try:
            hr, _ = win32file.ReadFile(self.handle, buffer, overlapped)
            return bytes(buffer[:self._finish(overlapped, hr)])
        except pywintypes.error as error:
            if error.winerror in (109, 232, 233):   # the other end closed
                return b""
            raise OSError(error.strerror) from error

    def sendall(self, data: bytes) -> None:
        import pywintypes
        import win32file

        sent = 0
        try:
            while sent < len(data):
                overlapped = _overlapped()
                hr, _ = win32file.WriteFile(self.handle, data[sent:sent + CHUNK], overlapped)
                sent += self._finish(overlapped, hr)
        except pywintypes.error as error:
            raise OSError(error.strerror) from error


def _overlapped():
    import pywintypes
    import win32event

    overlapped = pywintypes.OVERLAPPED()
    overlapped.hEvent = win32event.CreateEvent(None, True, False, None)
    return overlapped


def _security(sid: str):
    """This account everything, the box of ``sid`` what a client needs, and a label that lets a low-integrity client write."""
    import win32api
    import win32security as security

    token = security.OpenProcessToken(win32api.GetCurrentProcess(), 0x8)
    account = security.GetTokenInformation(token, security.TokenUser)[0]
    grants = security.ACL()
    grants.AddAccessAllowedAce(security.ACL_REVISION, SERVER_RIGHTS, account)
    grants.AddAccessAllowedAce(security.ACL_REVISION, CLIENT_RIGHTS, security.ConvertStringSidToSid(sid))
    label = security.ACL()
    label.AddMandatoryAce(security.ACL_REVISION_DS, 0, 0x1, security.ConvertStringSidToSid("S-1-16-4096"))
    descriptor = security.SECURITY_DESCRIPTOR()
    descriptor.SetSecurityDescriptorDacl(1, grants, 0)
    descriptor.SetSecurityDescriptorSacl(1, label, 0)
    attributes = security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = descriptor
    return attributes


class PipeServer:
    """A listener on the pipe ``name`` whose connections are each handed once to ``handler(connection)`` on a thread of its own."""

    def __init__(self, name: str, handler: Callable[[PipeConnection], None], *, sid: str, admit: Callable[[int], bool],  # noqa: PLR0913
                 stopped: Callable[[], None] | None = None, limit: int | None = None) -> None:
        self.address, self.handler, self.sid, self.admit, self.stopped = name, handler, sid, admit, stopped
        self.limit = limit or connection_bound()
        self.refused = 0
        self._stop: object | None = None
        self._live = 0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        import win32event

        self._stop = win32event.CreateEvent(None, True, False, None)
        first = self._instance(first=True)
        self._thread = threading.Thread(target=self._accept, args=(first,), daemon=True)
        self._thread.start()
        return self.address

    def _instance(self, *, first: bool = False):
        import pywintypes
        import win32pipe

        opened = 0x3 | 0x40000000 | (0x00080000 if first else 0)   # duplex, overlapped, and FIRST_PIPE_INSTANCE on the name's first
        try:
            return win32pipe.CreateNamedPipe(self.address, opened, 0x8,   # PIPE_REJECT_REMOTE_CLIENTS, byte mode
                                             255, CHUNK, CHUNK, 0, _security(self.sid))
        except pywintypes.error as error:
            raise OSError(f"the session pipe could not be made: {error.strerror}") from error

    def _accept(self, handle: object) -> None:
        import pywintypes
        import win32event
        import win32file
        import win32pipe

        while True:
            try:
                overlapped = _overlapped()
                hr = win32pipe.ConnectNamedPipe(handle, overlapped)
                if hr == 997 and win32event.WaitForMultipleObjects([overlapped.hEvent, self._stop], False, win32event.INFINITE) != win32event.WAIT_OBJECT_0:
                    win32file.CancelIo(handle)
                    break
                following = self._instance()
            except (pywintypes.error, OSError):
                if win32event.WaitForSingleObject(self._stop, 0) != win32event.WAIT_OBJECT_0 and self.stopped is not None:
                    with contextlib.suppress(OSError, ValueError, RuntimeError):
                        self.stopped()
                break
            self._connected(handle)
            handle = following
        handle.Close()

    def _connected(self, handle: object) -> None:
        import pywintypes
        import win32pipe

        with self._lock:
            full = self._live >= self.limit
            self._live += 0 if full else 1
        try:
            admitted = not full and bool(self.admit(win32pipe.GetNamedPipeClientProcessId(handle)))
        except (pywintypes.error, OSError, ValueError):
            admitted = False
        if not admitted:
            self.refused += 1
            self._drop(handle, counted=not full)
            return
        threading.Thread(target=self._serve, args=(handle,), daemon=True).start()

    def _serve(self, handle: object) -> None:
        try:
            with contextlib.suppress(OSError, ValueError):
                self.handler(PipeConnection(handle, self._stop, IDLE_SECONDS))
        finally:
            self._drop(handle)

    def _drop(self, handle: object, *, counted: bool = True) -> None:
        import pywintypes

        with contextlib.suppress(pywintypes.error):   # closed and not disconnected: the client still reads what was written and not yet taken
            handle.Close()
        if counted:
            with self._lock:
                self._live -= 1

    def live(self) -> int:
        with self._lock:
            return self._live

    def stop(self) -> None:
        import win32event

        if self._stop is not None:
            win32event.SetEvent(self._stop)
        if self._thread is not None:
            self._thread.join(timeout=5)
