"""Whatever answers on a model server's port, the code that asks it gets its own "no answer" or a declared refusal.

A real loopback listener answers each real caller with a broken or hostile reply: a status line that is not HTTP, a body
cut short, a body larger than any caller takes, a silence, and bodies that are not the JSON the caller expects. The
caller must return what it returns when a server says nothing, or raise `ServerError`; any other exception, a hang or an
unbounded read is the attack landing."""

from __future__ import annotations

import getpass
import os
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from poolhouse import http
from poolhouse.bench import backends, holding
from poolhouse.client import counters, health, ollama
from poolhouse.client.chat import Client
from poolhouse.client.settings import Transport
from poolhouse.decide import router
from poolhouse.fleet import launch, serving, ui
from poolhouse.http import ServerError
from poolhouse.serve import reclaim, unmanaged

pytestmark = pytest.mark.redteam

LIMIT = 1 << 16
"""The body limit of these runs, so an oversize answer is a megabyte and not gigabytes."""
WAIT_S = 0.3


def _head(length: int) -> bytes:
    return f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {length}\r\nConnection: close\r\n\r\n".encode()


def _whole(body: bytes) -> bytes:
    return _head(len(body)) + body


BROKEN: dict[str, tuple[bytes, bool]] = {
    # mode: (what is sent, whether the connection is then held open)
    "not-http": (b"banana\r\n\r\n", False),
    "cut-short": (_head(1000) + b'{"data": [', False),
    "stalled-body": (_head(1000) + b'{"data": [', True),
    "silent": (b"", True),
    "oversize": (_whole(b'{"data": "' + b"x" * (16 * LIMIT) + b'"}'), False),
}
"""Answers that never arrive whole: every caller must say what it says of a server that does not answer."""

HOSTILE: dict[str, bytes] = {
    "not-text": _whole(b"\xff\xfe\x00{"),
    "deep": _whole(b"[" * 60_000),
    "huge-number": _whole(b'{"total_slots": ' + b"9" * 10_000 + b"}"),
    "a-list": _whole(b"[1]"),
    "a-word": _whole(b'"x"'),
    "null": _whole(b"null"),
    "wrong-types": _whole(b'{"data": 7, "tokens": 7, "content": [1], "default_generation_settings": 7, '
                          b'"total_slots": "x", "models": 7, "model_path": [1], "metrics": 7}'),
}
"""Whole answers with the wrong content: a caller returns its declared type or raises `ServerError`."""


@contextmanager
def answering(reply: bytes, hold: bool) -> Iterator[int]:
    """The port of a loopback listener that answers every request with ``reply``, then holds the connection when ``hold``."""
    listener = socket.create_server(("127.0.0.1", 0))
    done = threading.Event()

    def one(connection: socket.socket) -> None:
        with connection:
            connection.settimeout(10)
            try:
                connection.recv(65536)
                connection.sendall(reply)
                if hold:
                    done.wait(30)
            except OSError:
                return  # the caller hung up, which is what an oversize answer should make it do

    def accept() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        done.set()
        listener.close()


def _client() -> Callable[[str], Client]:
    return lambda url: Client(url, transport=Transport(api="llama", timeout=WAIT_S, tries=1))


def _examined(url: str, port: int) -> bool:
    found = {"pid": 1, "ip": "127.0.0.1", "exe": "llama-server", "rss": 0, "user": getpass.getuser(),
             "uid": os.getuid() if hasattr(os, "getuid") else None}
    return unmanaged.examine(port, find=lambda _port: found).ok


class Refused:
    """The caller's declared failure is to raise `ServerError`."""


#: caller: (the call, what it says when nothing usable answers, the types it may return for a whole hostile answer)
CALLERS: dict[str, tuple[Callable[[str, int], Any], Any, tuple[type, ...]]] = {
    "health.is_healthy": (lambda u, p: health.is_healthy(u, timeout=WAIT_S), False, (bool,)),
    "health.refuses_key": (lambda u, p: health.refuses_key(u, timeout=WAIT_S), False, (bool,)),
    "health.reported_models": (lambda u, p: health.reported_models(u, timeout=WAIT_S), [], (list,)),
    "health.serving_params": (lambda u, p: health.serving_params(u, timeout=WAIT_S), None,
                              (health.ServingParams, type(None))),
    "counters.metrics_text": (lambda u, p: counters.metrics_text(u, timeout=WAIT_S), "", (str,)),
    "ollama.fetch": (lambda u, p: ollama.fetch("/api/version", base_url=u, timeout=WAIT_S), Refused, (dict,)),
    "chat.tokenize": (lambda u, p: _client()(u).tokenize("a"), Refused, (list,)),
    "chat.detokenize": (lambda u, p: _client()(u).detokenize([1]), Refused, (str,)),
    "backends.props_of": (lambda u, p: backends.props_of(u), {}, (dict,)),
    "holding.busy": (lambda u, p: holding.busy(u), -1, (int,)),
    "holding.slot_count": (lambda u, p: holding.slot_count(u), -1, (int,)),
    "reclaim.busy_now": (lambda u, p: reclaim.busy_now(u, timeout=WAIT_S), None, (bool, type(None))),
    "reclaim.all_busy": (lambda u, p: reclaim.all_busy(u, timeout=WAIT_S), False, (bool,)),
    "launch._health": (lambda u, p: launch._health(p, timeout=WAIT_S), None, (dict, type(None))),
    "router._reachable": (lambda u, p: bool(router._reachable(u, "")), True, (bool,)),
    "serving.answers": (lambda u, p: serving.answers(p, timeout=WAIT_S), False, (bool,)),
    "unmanaged.examine": (_examined, False, (bool,)),
    "ui._scraped": (lambda u, p: ui._scraped(u + "/metrics").get("serving"), False, (bool,)),
}


@pytest.fixture(autouse=True)
def small_bounds(monkeypatch):
    monkeypatch.setattr(http, "MOST_BODY", LIMIT)
    monkeypatch.setattr(ui, "SCRAPE_TIMEOUT_S", WAIT_S)


@pytest.mark.parametrize("mode", BROKEN)
@pytest.mark.parametrize("name", CALLERS)
def test_an_answer_that_never_arrives_whole_is_no_answer(name, mode):
    call, nothing, _ = CALLERS[name]
    reply, hold = BROKEN[mode]
    with answering(reply, hold) as port:
        if nothing is Refused:
            with pytest.raises(ServerError):
                call(f"http://127.0.0.1:{port}", port)
        else:
            assert call(f"http://127.0.0.1:{port}", port) == nothing


@pytest.mark.parametrize("mode", HOSTILE)
@pytest.mark.parametrize("name", CALLERS)
def test_a_whole_answer_of_the_wrong_content_gives_the_declared_type_or_a_refusal(name, mode):
    call, _, types = CALLERS[name]
    with answering(HOSTILE[mode], False) as port:
        try:
            said = call(f"http://127.0.0.1:{port}", port)
        except ServerError:
            return
    assert isinstance(said, types), repr(said)[:200]
