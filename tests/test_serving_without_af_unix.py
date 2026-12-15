"""Stopping a serving listener where the platform has no unix sockets (Windows)."""

from __future__ import annotations

import socket

import pytest

from poolhouse.isolation import serving


def test_a_listener_stops_where_the_platform_has_no_unix_socket_family(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows' socket module has no AF_UNIX: stop() read it unconditionally, so every agent job ended with
    # "AttributeError: module 'socket' has no attribute 'AF_UNIX'" after it had already done its work.
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    server = serving.Server(socket.AF_INET, ("127.0.0.1", 0), lambda connection: None)
    server.stop()
