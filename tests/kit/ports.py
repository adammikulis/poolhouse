"""A loopback port nothing holds, for a test that starts its own server."""

from __future__ import annotations

import socket

from poolhouse.serve.ports import free_port as loopback_port


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    """A port on loopback that nothing holds: TCP by default, UDP with ``socket.SOCK_DGRAM`` (a beacon)."""
    if kind == socket.SOCK_STREAM:
        return loopback_port()  # inside a box the launcher gives, one of its window
    with socket.socket(socket.AF_INET, kind) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
