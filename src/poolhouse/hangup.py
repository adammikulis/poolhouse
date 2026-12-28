"""The one way to end a socket that another thread may be sending or receiving on.

Never ``SSLSocket.shutdown`` or ``close`` there: both drop the TLS object first, and a send running on the other thread then
goes out in the clear.
"""

from __future__ import annotations

import socket
import ssl
from contextlib import suppress

__all__ = ["hang_up"]


def hang_up(sock: socket.socket, *, release: bool = False) -> None:
    """Shut ``sock`` in both directions; ``release`` also gives back its handle.

    Each direction is shut by itself, because once the other end has shut its side macOS refuses to shut both together and
    shuts neither."""
    for how in (socket.SHUT_WR, socket.SHUT_RD):
        with suppress(OSError):
            socket.socket.shutdown(sock, how)
    if not release:
        return
    with suppress(OSError):
        if not isinstance(sock, ssl.SSLSocket):
            sock.close()
        elif sock._io_refs <= 0:   # as ``close`` counts it: a file made from the socket is still reading from the handle
            socket.close(sock.detach())
