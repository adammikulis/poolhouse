"""The listener the other devices of this pool reach, for a daemon that otherwise listens on its own machine alone.

Open only while this device is in a pool: the keeper of the daemon's service binding asks `MemberDoor.endpoint` when the node says it is, and
closes the door when it says it is not. It serves the daemon's request handler over TLS 1.3 to a client that shows the certificate of a
current member's compute service, and nothing to anyone else: no plain HTTP, no route without that certificate. The loopback listener is
untouched. Nothing here changes a firewall; where Windows would block it, that is said.
"""

from __future__ import annotations

import contextlib
import hashlib
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler

from poolhouse import lan as lan_policy
from poolhouse.log import say, warn

from . import tls, windows_firewall
from .framing import LimitedServer
from .service_pool import ASKS_ONLY, Pool

__all__ = ["MemberDoor"]


class MemberDoor:
    """``listener`` is the daemon's ``(handler, port)``; ``address`` is this machine's own on the network now."""

    def __init__(self, listener: Callable[[], tuple[type[BaseHTTPRequestHandler], int]], identity: Callable[[], tls.Identity],
                 members: Pool, address: Callable[[], str]) -> None:
        self.listener, self.identity, self.members, self.address = listener, identity, members, address
        self.server: LimitedServer | None = None
        self._bound = ""
        self._said = ""

    def endpoint(self) -> str:
        """Open the door at this machine's address now, moving it when the address changed, and say where members reach it;
        `ASKS_ONLY` where it cannot open (the network is not allowed here, there is none, or the port is taken)."""
        address = self.address() if lan_policy.allowed() else ""
        if address in ("", "127.0.0.1", "0.0.0.0"):  # noqa: S104 - compared, never bound
            self.close()
            return ASKS_ONLY
        if address != self._bound:
            self.close()
        try:
            server = self.server or self._open(address)
        except OSError as exc:
            if str(exc) != self._said:   # said once, and again only when the reason changes
                self._said = str(exc)
                warn(f"other devices cannot call this one: {address} did not open: {exc}")
            return ASKS_ONLY
        return f"https://{f'[{address}]' if ':' in address else address}:{server.server_address[1]}"

    def _open(self, address: str) -> LimitedServer:
        handler, port = self.listener()
        server = self.server = LimitedServer((address, port), handler, tls=tls.member_context(self.identity(), self.members, required=True, fresh_s=1.0),
                                    admits=lambda der: self.members.authorize(hashlib.sha256(der).hexdigest()))
        self._bound, self._said = address, ""
        threading.Thread(target=self.server.serve_forever, name="member-listener", daemon=True).start()
        say(f"  members of the pool reach this device at {address}:{self.server.server_address[1]}", flush=True)
        if sys.platform == "win32":   # says what keeps them out; changes nothing
            threading.Thread(target=windows_firewall.check, daemon=True).start()
        return server

    def close(self) -> None:
        server, self.server, self._bound = self.server, None, ""
        if server is not None:
            with contextlib.suppress(OSError):
                server.shutdown()
                server.server_close()
