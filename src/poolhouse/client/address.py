"""A provider's address as the URL requests go to, and whether a key may go there.

`parse_url` takes what a person writes -- ``http(s)://host[/v1]``, ``openai://host/model`` or ``ollama://host:port/tag`` -- and is the one
place it becomes a base URL. Every caller adds ``/v1/...`` or a native route to what it returns, and a key is never readable on a network:
it goes over https, or plain http to this device's own loopback address.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from poolhouse import macauth
from poolhouse.lan import loopback_host

APIS = ("llama", "openai", "ollama")
PROGRAMS = ("ollama", "openai")
"""The programs a URL can name ahead of its host, each the api it is spoken to with."""
HOSTED_OPENAI = "api.openai.com"


def refuse_readable_key(url: str, key: str | None) -> None:
    """Raise ValueError, without the key in it, when ``key`` would be sent to ``url`` in plain http to another machine."""
    parts = urlsplit(url)
    if key and parts.scheme.lower() == "http" and not loopback_host(parts.hostname or ""):
        raise ValueError(f"a key is not sent over plain http to {parts.hostname}, where anyone on the network could read it; "
                         "use https, or a server on this device's loopback address")


def parse_url(base_url: str, api: str | None = None, key: str | None = None) -> tuple[str, str, str | None]:
    """``(url, api, model)`` from a provider's address and the ``key`` that goes with it.

    ``ollama://host:port/tag`` names all three and is plain http. ``openai://host/model`` names all three and is https for the hosted
    API, or when a key goes to another machine; else plain http. An http(s) URL loses a trailing ``/v1``, names the hosted API by its
    host, and is otherwise llama.cpp's. A fleet MAC secret signs a request and is never sent, so it is no key here.
    """
    url = base_url.rstrip("/")
    parts = urlsplit(url)
    program = parts.scheme.lower()
    sent = "" if key and key.startswith(macauth.PREFIX) else key
    model: str | None = None
    if program in PROGRAMS:
        host = parts.hostname or ""
        secure = program == "openai" and not loopback_host(host) and bool(sent or host == HOSTED_OPENAI)
        url = f"{'https' if secure else 'http'}://{parts.netloc}"
        model = parts.path.strip("/") or None
        api = api or program
    else:
        if parts.path.rstrip("/").endswith("/v1"):
            url = url.removesuffix("/v1")
        if parts.hostname == HOSTED_OPENAI:
            api = api or "openai"
    api = api or "llama"
    if api not in APIS:
        raise ValueError(f"unknown api {api!r}; one of {', '.join(APIS)}")
    refuse_readable_key(url, sent)
    return url, api, model
