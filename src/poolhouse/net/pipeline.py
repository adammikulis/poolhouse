"""The one place a request to a host outside this machine is made.

`Pipeline.get` and `Pipeline.open` read pages and API answers; `Pipeline.download` (in
``download.py``) brings a file in through staging. Every request is checked against the host
policy, resolved once and connected to the address that was checked, re-checked on every
redirect, bounded in bytes and time, and sent without cookies. HTTPS is verified and a redirect
from HTTPS to HTTP is refused.
"""

from __future__ import annotations

import contextlib
import re
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from poolhouse import http, httpguard
from poolhouse.httpguard import Fetched, Limits, Refused, Resolver
from poolhouse.net import observed, policy as hosts
from poolhouse.net.policy import mirror_netloc
from poolhouse.net.scan import Scanner, ScanPolicy
from poolhouse.net.scanners import default_scanners

__all__ = ["ASK", "PAGE", "Ask", "Pipeline", "Reply", "bearer", "default", "library", "use"]

PAGE = Limits(max_bytes=8 * 1024 * 1024, deadline_s=60.0)
"""The limits of a page or an API answer held in memory."""


@dataclass(frozen=True, slots=True)
class Ask:
    """How one request is made: its ``purpose`` (named in a refusal), extra ``headers``, a bearer
    ``token`` (https only), whether the host policy applies (``admit``), retries, a size cap and ``private`` hosts the person named that may be on this
    network. ``method`` and ``data`` make it a POST or PUT; ``timeout`` and ``deadline_s`` replace the pipeline's, a zero keeps them;
    ``follow_redirects`` False returns a redirect as the answer; ``resolver`` answers for DNS (a destination fixed to one address); ``vet`` is
    called with every URL after the host policy and raises to refuse (a destination fixed to one URL)."""

    purpose: str = "fetch"
    headers: dict[str, str] = field(default_factory=dict)
    token: str = ""
    admit: bool = True
    tries: int = 1
    backoff: float = 0.5
    max_bytes: int = 0
    private: tuple[str, ...] = ()
    check: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    method: str = "GET"
    data: bytes | None = field(default=None, repr=False)
    timeout: float = 0.0
    deadline_s: float = 0.0
    follow_redirects: bool = True
    resolver: Resolver | None = field(default=None, repr=False, compare=False)
    vet: Callable[[str], None] | None = field(default=None, repr=False, compare=False)


ASK = Ask()


def mirror_hosts() -> frozenset[str]:
    """The host of ``$HF_ENDPOINT``: a mirror the person named may be on this network.

    With an explicit port the entry is ``host:port``, so a redirect from the mirror to another
    port on the same machine (a CDN stand-in, a service next door) is checked as any other host."""
    return frozenset({mirror_netloc()} - {""})


class Headers(dict[str, str]):
    """Response headers looked up whatever the case of the name."""

    def get(self, name: str, default: Any = None) -> Any:  # type: ignore[override]
        return super().get(name.lower(), default)

    def __getitem__(self, name: str) -> str:
        return super().__getitem__(name.lower())

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and super().__contains__(name.lower())

    def get_content_charset(self) -> str | None:
        """The charset of the content type, or None."""
        match = re.search(r"charset=([\w.-]+)", self.get("content-type", ""), re.IGNORECASE)
        return match.group(1) if match else None


class Reply:
    """An open answer: ``status``, ``headers`` (names lower-cased), ``geturl()`` and ``read``."""

    def __init__(self, shown: httpguard.Streaming) -> None:
        self.status, self.headers, self.url = shown.status, Headers(shown.headers), shown.url
        self.redirects = shown.redirects
        self._chunks, self._buffer = shown.chunks, b""

    def geturl(self) -> str:
        """The URL the answer came from, after redirects."""
        return self.url

    def read(self, size: int = -1) -> bytes:
        """Up to ``size`` bytes of the body (all of it for -1)."""
        while size < 0 or len(self._buffer) < size:
            chunk = next(self._chunks, b"")
            if not chunk:
                break
            self._buffer += chunk
        if size < 0:
            out, self._buffer = self._buffer, b""
        else:
            out, self._buffer = self._buffer[:size], self._buffer[size:]
        return out


@dataclass
class Pipeline:
    """Policy, limits and scanners that every fetch and download goes through."""

    policy: hosts.Policy = field(default_factory=hosts.default)
    limits: Limits = PAGE
    scanners: list[Scanner] = field(default_factory=default_scanners)
    scan_policy: ScanPolicy = field(default_factory=ScanPolicy.load)
    sleep: Callable[[float], None] = time.sleep

    def limited(self, purpose: str, *, admit: bool = True, **changes: object) -> Limits:
        """This pipeline's limits with ``changes`` applied and, when ``admit``, the host
        policy checked on every hop."""
        vet = (lambda url: self.policy.admit(url, purpose)) if admit else None
        changes.setdefault("allow_hosts", self.limits.allow_hosts)
        changes["allow_hosts"] = frozenset(changes["allow_hosts"]) | mirror_hosts()  # type: ignore[arg-type]
        return replace(self.limits, vet=vet, **changes)  # type: ignore[arg-type]

    def get(self, url: str, ask: Ask = ASK) -> Fetched:
        """``url``'s answer (a POST when ``ask`` carries ``data``). `Refused` for a host the policy does not admit, a private
        address at any hop, a downgrade, or a body over the limit."""
        limits = self._limits(ask)
        try:
            got = httpguard.fetch(url, method=ask.method, data=ask.data,
                                  headers=bearer(url, ask.headers, ask.token, self.plain()), limits=limits)
        except Refused as exc:
            observed.refused(url, exc)
            raise
        observed.fetched(url, got.url, got.redirects, len(got.body), got.headers.get("content-type", ""))
        return got

    def plain(self) -> frozenset[str]:
        """Hosts a token may be sent to without TLS: those named as private-network hosts."""
        return self.limits.allow_hosts | httpguard.allowed_hosts() | mirror_hosts()

    def _limits(self, ask: Ask) -> Limits:
        changes: dict[str, object] = {name: value for name in ("max_bytes", "timeout", "deadline_s", "resolver")
                                      if (value := getattr(ask, name))}
        if not ask.follow_redirects:
            changes["follow_redirects"] = False
        if ask.private:
            changes["allow_hosts"] = self.limits.allow_hosts | frozenset(ask.private)
        limits = self.limited(ask.purpose, admit=ask.admit, **changes)
        policy_vet = limits.vet

        def vet(url: str) -> None:
            if ask.check is not None:
                ask.check()
            if policy_vet is not None:
                policy_vet(url)
            if ask.vet is not None:
                ask.vet(url)
            if ask.check is not None:
                ask.check()

        return replace(limits, vet=vet)

    @contextlib.contextmanager
    def open(self, url: str, ask: Ask = ASK) -> Iterator[Reply]:
        """An answer to read in pieces. A status of 400 or more is `http.ServerError`
        (retried ``tries`` times for 429 and 5xx)."""
        limits, sent, tries = self._limits(ask), bearer(url, ask.headers, ask.token, self.plain()), max(1, ask.tries)
        for attempt in range(tries):
            with httpguard.stream(url, headers=sent, limits=limits) as shown:
                if shown.status < 400:
                    observed.fetched(url, shown.url, shown.redirects, 0,
                                     shown.headers.get("content-type", ""))
                    yield Reply(shown)
                    return
                error = http.ServerError(f"{http.shown(url)} -> HTTP {shown.status}",
                                         status=shown.status, headers=shown.headers)
            if shown.status not in httpguard.RETRY_STATUS or attempt == tries - 1:
                raise error
            self.sleep(ask.backoff * (attempt + 1))

    def json(self, url: str, ask: Ask = ASK) -> object:
        """``url``'s answer parsed as JSON; `http.ServerError` for a 4xx or 5xx."""
        import json

        got = self.get(url, replace(ask, headers={"Accept": "application/json", **ask.headers}))
        if got.status >= 400:
            raise http.ServerError(f"{http.shown(url)} -> HTTP {got.status}", status=got.status,
                                   headers=got.headers)
        try:
            return json.loads(got.body)
        except ValueError as exc:
            raise http.ServerError(f"{http.shown(url)} returned non-JSON") from exc


def bearer(url: str, headers: dict[str, str] | None, token: str,
           plain: frozenset[str] = frozenset()) -> dict[str, str]:
    """``headers`` with ``token`` as a bearer credential; `Refused` unless the URL is https or
    its host is one of ``plain`` (a mirror on this network the person named)."""
    sent = dict(headers or {})
    if token:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" and not ({(parts.hostname or "").lower(), parts.netloc.lower()}
                                            & plain):
            raise Refused("a token is sent over https only")
        sent["Authorization"] = f"Bearer {token}"
    return sent


_CURRENT: Pipeline | None = None
_STANDARD: dict[str, Pipeline] = {}


def default() -> Pipeline:
    """The pipeline in force: the one `use` installed, else the standard one, which admits the built-in
    hosts and the hosts a person approved."""
    if _CURRENT is not None:
        return _CURRENT
    if "app" not in _STANDARD:
        _STANDARD["app"] = Pipeline()
    return _STANDARD["app"]


def library() -> Pipeline:
    """The pipeline a program names to reach any host: the one `use` installed, else a standard one that
    admits every host. Addresses, redirects, size limits and scanning apply as in `default`."""
    if _CURRENT is not None:
        return _CURRENT
    if "library" not in _STANDARD:
        _STANDARD["library"] = Pipeline(policy=hosts.Policy(allowed=hosts.ANYWHERE))
    return _STANDARD["library"]


def named() -> Pipeline:
    """The pipeline for a URL the caller named (`net.get` or `net.download` given no pipeline): the one `use` installed,
    else a standard one that also fetches any https URL, with no reputation hold. Addresses, redirects, size limits,
    digests and scanning apply as in `default`. Poolhouse's own code passes `default`, so a URL another device, a page or a
    model supplied never comes through here."""
    if _CURRENT is not None:
        return _CURRENT
    if "named" not in _STANDARD:
        _STANDARD["named"] = Pipeline(policy=hosts.Policy(person=True))
    return _STANDARD["named"]


@contextlib.contextmanager
def use(pipeline: Pipeline) -> Iterator[Pipeline]:
    """Make ``pipeline`` the default for the block; a test points the world at a local server."""
    global _CURRENT
    before = _CURRENT
    _CURRENT = pipeline
    try:
        yield pipeline
    finally:
        _CURRENT = before

