"""The computer's whole app on a linked phone (docs/phone-api.md, "The whole app"): the page and every ``/ui`` route, over the phone
listener's pinned TLS, as a signed-in session of the linked phone.

A phone opens it with a signed request (`Api.ui_session`) whose answer is a one-use path. Its first visit trades that ticket for the page's
own session cookie (`fleet.session.Sessions`, origin ``linked-phone``, a credential the server checked), and every later request that
carries the cookie of a session a linked phone opened is passed to the daemon's own page on this computer's loopback, as the app's window
reaches it. Nothing else is passed: a request without such a cookie, or for any path outside ``/ui``, is refused here, so the listener
never lends its loopback address to anyone who is not a linked phone. Removing the phone closes its sessions."""

from __future__ import annotations

import contextlib
import http.client
import secrets
import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from ..framing import read_body
from ..session import COOKIE, Sessions, parse_cookie, same
from .errors import ApiError

__all__ = ["ENTER", "MOST_PAGE_BODY", "ORIGIN", "Door", "Page"]

ENTER = "/phone/v1/ui/enter"
ORIGIN = "linked-phone"
"""The origin of a page session a linked phone opened: its signature was checked, so the session is credentialed."""
WHO = "phone"
TICKET_S = 60.0
MOST_TICKETS = 8
MOST_PAGE_BODY = 64 * 1024 * 1024
"""Bytes of one request to the page: an upload of a file the app takes fits."""
CHUNK = 1 << 16
UPSTREAM_S = 600.0
HOP = frozenset({"connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade", "host", "content-length"})


@dataclass(frozen=True)
class Page:
    """Where the daemon's page answers on this computer: loopback, its port, and the context that pins its certificate (None for plain
    HTTP, a daemon that listens on loopback alone)."""

    port: int
    context: ssl.SSLContext | None = None


class Door:
    """The tickets and sessions of linked phones on the page ``ui`` (`fleet.ui.UI`), whose daemon ``page`` says where it answers."""

    def __init__(self, ui: Any, page: Callable[[], Page | None], linked: Callable[[str], bool],
                 clock: Callable[[], float] = time.time) -> None:
        self.ui, self.page, self.linked, self.clock = ui, page, linked, clock
        self._tickets: dict[str, tuple[str, float]] = {}
        self._sessions: dict[str, str] = {}
        """Page session id -> the phone that opened it."""
        self._lock = threading.Lock()

    @property
    def sessions(self) -> Sessions:
        return self.ui.sessions

    def ticket(self, phone: str) -> str:
        """A one-use ticket for ``phone``'s next page session, good for `TICKET_S` seconds; the path that spends it."""
        now = self.clock()
        with self._lock:
            self._tickets = {t: held for t, held in self._tickets.items() if held[1] > now}
            if sum(1 for held in self._tickets.values() if held[0] == phone) >= MOST_TICKETS:
                raise ApiError(429, "slow_down", "Too many app sessions are waiting to open; use one or wait a minute.")
            ticket = secrets.token_urlsafe(24)
            self._tickets[ticket] = (phone, now + TICKET_S)
        return f"{ENTER}?ticket={ticket}"

    def _spend(self, ticket: str) -> str:
        now = self.clock()
        with self._lock:
            held = next((t for t in self._tickets if same(t, ticket)), None)
            phone, expires = self._tickets.pop(held, ("", 0.0)) if held is not None else ("", 0.0)
        return phone if expires > now and self.linked(phone) else ""

    def enter(self, query: str) -> tuple[str, str]:
        """Spend the ticket of ``query``: the phone and the ``Set-Cookie`` of its new page session. `ApiError` for a ticket that is not live."""
        ticket = urllib.parse.parse_qs(query).get("ticket", [""])[0]
        phone = self._spend(ticket) if 16 <= len(ticket) <= 64 else ""
        if not phone:
            raise ApiError(403, "refused", "That link to the app has been used or has expired. Open the app again from the phone.")
        session = self.sessions.open(WHO, ORIGIN)
        with self._lock:
            self._sessions[session.sid] = phone
        self.ui.record("session.open", who=WHO, origin=ORIGIN, phone=phone)
        return phone, self.sessions.cookie_header(session, secure=True)

    def phone_of(self, cookie_header: str) -> str:
        """The linked phone whose live page session the cookie names, or empty."""
        sid = parse_cookie(cookie_header, COOKIE)
        with self._lock:
            phone = self._sessions.get(sid, "")
        if not phone:
            return ""
        if self.sessions.get(sid) is None or not self.linked(phone):
            self.sessions.close(sid)
            with self._lock:
                self._sessions.pop(sid, None)
            return ""
        return phone

    def close(self, phone: str) -> None:
        """End every page session ``phone`` opened, and its tickets."""
        with self._lock:
            ended = [sid for sid, held in self._sessions.items() if held == phone]
            self._sessions = {sid: held for sid, held in self._sessions.items() if held != phone}
            self._tickets = {t: held for t, held in self._tickets.items() if held[0] != phone}
        for sid in ended:
            self.sessions.close(sid)

    def forward(self, handler: Any) -> tuple[int, list[tuple[str, str]], Iterator[bytes]]:
        """Pass ``handler``'s request to the page as it came, for a linked phone's session; the page's status, headers and body."""
        path = handler.path
        route = path.split("?")[0]
        if not (route == "/ui" or route.startswith("/ui/")) or ".." in route.split("/"):
            raise ApiError(404, "missing", "There is no such request.")
        if not self.phone_of(handler.headers.get("Cookie", "")):
            raise ApiError(401, "unlinked", "Open the app from the linked phone: this page session is not one of a linked phone.")
        page = self.page()
        if page is None:
            raise ApiError(503, "unavailable", "The computer's app is not running.")
        body = read_body(handler, MOST_PAGE_BODY)
        link = (http.client.HTTPSConnection("127.0.0.1", page.port, context=page.context, timeout=UPSTREAM_S) if page.context
                else http.client.HTTPConnection("127.0.0.1", page.port, timeout=UPSTREAM_S))
        try:
            link.putrequest(handler.command, path, skip_host=True, skip_accept_encoding=True)
            link.putheader("Host", f"127.0.0.1:{page.port}")
            for name, value in handler.headers.items():
                if name.lower() not in HOP:
                    link.putheader(name, value)
            link.putheader("Content-Length", str(len(body)))
            link.endheaders(body or None)
            answer = link.getresponse()
        except (OSError, http.client.HTTPException) as why:
            link.close()
            raise ApiError(502, "unavailable", f"The computer's app did not answer: {why}") from why
        headers = [(name, value) for name, value in answer.getheaders() if name.lower() not in HOP]
        if length := answer.getheader("Content-Length"):
            headers.append(("Content-Length", length))
        return answer.status, headers, _pieces(link, answer)


def _pieces(link: http.client.HTTPConnection, answer: http.client.HTTPResponse) -> Iterator[bytes]:
    """The page's body as it is written: a stream of events arrives as it is sent."""
    try:
        while piece := answer.read1(CHUNK):
            yield piece
    finally:
        with contextlib.suppress(OSError):
            answer.close()
        link.close()
