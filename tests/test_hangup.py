"""A thread that does not own a socket ends its calls and frees nothing (`poolhouse.hangup`), asked of each system.

Cancellation is what is driven here, on real loopback sockets, plain, TLS and pinned. These also run on Windows in CI.

What ends a blocked call differs. On macOS the shutdown does. On Windows it sends the end of the stream and no more: a blocked
handshake or read ends when the other end, seeing that, closes; a plain send there is taken into the buffers and never waits.
"""

import contextlib
import os
import socket
import threading
import time

import pytest

from poolhouse import http
from poolhouse.fleet import tls


@pytest.fixture(scope="module")
def ident(tmp_path_factory):
    return tls.identity(tmp_path_factory.mktemp("tls"), "box")


@contextlib.contextmanager
def connected(ident, kind, *, handshaken=True):
    """A client socket of ``kind`` (plain, tls or pinned) with the other end of its connection; ``handshaken=False`` leaves a
    TLS client's handshake to the caller, against an end that says nothing."""
    with socket.create_server(("127.0.0.1", 0)) as listener, \
            socket.create_connection(listener.getsockname()[:2], timeout=5) as plain, listener.accept()[0] as other:
        if kind == "plain":
            yield plain, other
            return
        if kind == "pinned":
            context = tls.certificate_context(ident.beacon, context_type=tls.ExactContext)
            context.expected_der = ident.der
        else:
            context = tls.certificate_context(ident.beacon)
        other.settimeout(5)
        with context.wrap_socket(plain, do_handshake_on_connect=False) as client:
            if not handshaken:
                yield client, other
                return
            with tls.server_context(ident).wrap_socket(other, server_side=True, do_handshake_on_connect=False) as server:
                shake = threading.Thread(target=server.do_handshake)
                shake.start()
                client.do_handshake()
                shake.join(timeout=5)
                yield client, server


def calls(sock, sent):
    return {"handshake": lambda: sock.do_handshake(), "receive": lambda: sock.recv(6), "send": lambda: sock.sendall(sent)}


def cancel(sock):
    control = http.Cancellation()
    control.bind(sock)
    control.set()


WINDOWS = os.name == "nt"
BLOCKED = [("handshake", "tls"), ("receive", "plain"), ("receive", "tls"), ("send", "tls")]
if not WINDOWS:
    BLOCKED.append(("send", "plain"))


def close_at_the_end_of_the_stream(other):
    """What a server does when the client stops sending: read what is left, then close."""
    with contextlib.suppress(OSError):
        other.settimeout(10)
        while socket.socket.recv(other, 1 << 16):
            pass
    other.close()


@pytest.mark.parametrize("peer", ["closing"] if WINDOWS else ["silent", "closing"])
@pytest.mark.parametrize("timeout", [None, 20], ids=["unlimited", "timed"])
@pytest.mark.parametrize(("call", "kind"), BLOCKED)
def test_a_cancel_ends_a_blocked_call_at_once(ident, call, kind, timeout, peer):
    with connected(ident, kind, handshaken=call != "handshake") as (sock, other):
        sock.settimeout(timeout)

        def run():
            with contextlib.suppress(OSError):
                calls(sock, bytes(1 << 26))[call]()   # more than the buffers hold, so a send waits

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.3)
        assert thread.is_alive(), "the call is blocked"
        cancel(sock)
        if peer == "closing":
            close_at_the_end_of_the_stream(other)
        thread.join(5)
        assert not thread.is_alive()


@contextlib.contextmanager
def opened_next(what, tmp_path):
    """Open a file or a socket at once, and check afterwards that nothing was written to it or read from it."""
    if what == "file":
        path = tmp_path / "unrelated"
        path.write_bytes(b"UNTOUCHED")
        number = os.open(path, os.O_RDWR)
        try:
            yield
            assert os.lseek(number, 0, os.SEEK_CUR) == 0, "nothing was read from it"
        finally:
            os.close(number)
        assert path.read_bytes() == b"UNTOUCHED"
        return
    mine, theirs = socket.socketpair()
    with mine, theirs:
        theirs.sendall(b"UNTOUCHED")
        yield
        mine.settimeout(5)
        assert mine.recv(100) == b"UNTOUCHED", "nothing was read from it"
        theirs.setblocking(False)
        with pytest.raises(BlockingIOError):   # and nothing was written to it
            theirs.recv(1)


@pytest.mark.parametrize("what", ["file", "socket"])
@pytest.mark.parametrize(("call", "kind"), [(call, kind) for call in ("handshake", "send", "receive")
                                            for kind in ("plain", "tls", "pinned") if (call, kind) != ("handshake", "plain")])
def test_a_cancelled_connection_never_touches_what_is_opened_next(tmp_path, ident, call, kind, what):
    with connected(ident, kind, handshaken=call != "handshake") as (sock, _other):
        sock.settimeout(None)
        cancel(sock)
        with opened_next(what, tmp_path), contextlib.suppress(OSError):
            calls(sock, b"SECRET")[call]()
