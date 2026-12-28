"""The fixtures that fail a test that touches a real model server's port or a public host. `conftest.py` imports them."""

from __future__ import annotations

import errno
import inspect
import os
import socket

import pytest
from machine_guard import installed_ports

from poolhouse.testing import live

_GUARDED_PORTS = range(8080, 8100)
"""Where a stray model server would collide with one already serving."""


def _call_site() -> str:
    """The nearest frame outside this file and the socket module, as ``file:line``."""
    for frame in inspect.stack()[1:]:
        if frame.filename == __file__ or frame.filename.endswith(f"{os.sep}socket.py"):
            continue
        return f"{frame.filename}:{frame.lineno}"
    return "<unknown call site>"


@pytest.fixture(autouse=True)
def _no_real_ports(request):
    """No test binds a privileged or 8080-8099 port, or connects on loopback to 8080-8099 or to a port the machine's model servers and installed
    Poolhouse services listen on: the call is refused, and the test fails.

    2026-09-03: a test started a fake server on the default port through the real
    backend and killed the real Flash-Next that had been reading textbooks for
    twelve hours. 2026-11-27: connections that were only listed here reached the
    real server on 8080. Port 0 (ephemeral) stays allowed -- ``threaded_server``
    and the ``server`` fixture above both bind it. A test with a genuine reason to
    touch a real port opts out with ``@pytest.mark.real_port``.
    """
    if request.node.get_closest_marker("real_port"):
        yield []
        return

    installed_ports()   # read before the test can replace what lists the processes
    violations: list[str] = []
    real_bind = socket.socket.bind
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def refuse(what: str) -> None:
        violations.append(f"{what} at {_call_site()}")
        raise PermissionError(errno.EACCES, f"a test may not {what}")

    def guarded_bind(self, address):
        if isinstance(address, tuple) and len(address) >= 2:
            port = address[1]
            if port and (port < 1024 or port in _GUARDED_PORTS):
                refuse(f"bind to port {port}")
        return real_bind(self, address)

    def reach(real):
        def go(self, address):
            if isinstance(address, tuple) and len(address) >= 2:
                host, port = address[0], address[1]
                if host in ("127.0.0.1", "localhost", "::1", "") and (port in _GUARDED_PORTS or port in installed_ports()):
                    refuse(f"connect to {host}:{port}")
            return real(self, address)
        return go

    socket.socket.bind = guarded_bind
    socket.socket.connect, socket.socket.connect_ex = reach(real_connect), reach(real_connect_ex)
    try:
        yield violations
    finally:
        socket.socket.bind = real_bind
        socket.socket.connect, socket.socket.connect_ex = real_connect, real_connect_ex

    if violations:
        pytest.fail("a real port was touched:\n" + "\n".join(violations), pytrace=False)


@pytest.fixture(autouse=True)
def _no_public_network(request):
    """No test resolves, connects to or sends to a host beyond this machine and its LAN.

    A UDP socket may ``connect`` anywhere: that only picks the local address and sends nothing.

    A test marked ``live_api`` or ``live_net`` is skipped unless its switch is set, so what
    reaches this fixture with one of them is already allowed.
    """
    if request.node.get_closest_marker("live_api") or request.node.get_closest_marker("live_net"):
        yield
        return

    violations: list[str] = []
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_sendto, real_resolve = socket.socket.sendto, socket.getaddrinfo

    def refuse(what: str, host: object) -> None:
        violations.append(f"{what} {host} at {_call_site()}")
        raise OSError(f"a test reached {host}: set {live.LIVE_NET}=1 and mark it live_net")

    def connect(self, address):
        if self.type != socket.SOCK_DGRAM and isinstance(address, tuple) and live.outside(address[0]):
            refuse("connect to", address[0])
        return real_connect(self, address)

    def connect_ex(self, address):
        if self.type != socket.SOCK_DGRAM and isinstance(address, tuple) and live.outside(address[0]):
            refuse("connect to", address[0])
        return real_connect_ex(self, address)

    def sendto(self, data, *rest):
        address = rest[-1]
        if isinstance(address, tuple) and live.outside(address[0]):
            refuse("send to", address[0])
        return real_sendto(self, data, *rest)

    def resolve(host, *args, **kwargs):
        if live.outside(host):
            refuse("resolve", host)
        return real_resolve(host, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.socket.sendto, socket.getaddrinfo = sendto, resolve
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex = real_connect, real_connect_ex
        socket.socket.sendto, socket.getaddrinfo = real_sendto, real_resolve

    if violations:
        pytest.fail("a real remote host was reached:\n" + "\n".join(violations), pytrace=False)
