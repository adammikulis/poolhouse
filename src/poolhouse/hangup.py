"""The one way to end a socket from a thread that does not own it.

Such a thread only shuts the connection: it never calls ``close``, ``detach``, ``os.close`` or ``SSLSocket.shutdown``. Only
the owner frees the descriptor. A number freed under a running owner goes to the next file or socket opened, which the old
connection then writes into and reads from; and ``SSLSocket.shutdown`` and ``close`` drop the TLS object, after which a
send on the other thread goes out in the clear.
"""

from __future__ import annotations

import socket
from contextlib import suppress

__all__ = ["hang_up"]


def hang_up(sock: socket.socket) -> None:
    """Shut ``sock`` in both directions, which ends a call blocked on it; the owner still has to close it.

    Each direction is shut by itself, because once the other end has shut its side macOS refuses to shut both together and
    shuts neither."""
    for how in (socket.SHUT_WR, socket.SHUT_RD):
        with suppress(OSError):
            socket.socket.shutdown(sock, how)
