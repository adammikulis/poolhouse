"""``ph.serve.down`` of a lease held by a holder process of its own: the server stops with its last lease.

The broker is a process of this test's own that looks for no other server on the machine, each holder is the one `up` starts,
and every server is a canned one that answers as not being a model. The node is this test's own, under its state root, since the
session's node is shared through a symbolic link that Windows refuses an account without the privilege.
"""

from __future__ import annotations

import contextlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import node_orphans
import pytest
from machine_guard import stop_started

from poolhouse import node_binary as node_binary_module, node_launch, node_supervise
from poolhouse.serve import broker_wire, holding, public
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import canned_binary
from tests.model_pins import pinned

pytest_plugins = ["node_kit"]
pytestmark = [pytest.mark.usefixtures("named_context"), pytest.mark.slow, pytest.mark.timeout(600)]

SRC = str(Path(__file__).resolve().parent.parent / "src")

DAEMON = """
import os, sys, time
import poolhouse.serve.unmanaged as unmanaged
from poolhouse.serve import backend, broker, broker_wire
unmanaged.every_server = lambda: []
made, started = broker.Broker.__init__, backend.LlamaServerBackend.start


def init(self, *args, **kwargs):
    made(self, *args, **kwargs)
    self.scan = lambda: []


def start(self, *args, **kwargs):
    while os.path.exists(sys.argv[1]):
        time.sleep(0.1)
    return started(self, *args, **kwargs)


broker.Broker.__init__, backend.LlamaServerBackend.start = init, start
broker_wire.serve()
"""
"""The broker, whose starts wait for as long as the file its argument names exists."""


def until(found: Callable[[], object], what: str, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not found():
        assert time.monotonic() < deadline, f"not within {seconds:.0f}s: {what}; the broker says {broker_wire.status()}"
        time.sleep(0.1)


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def servers() -> list[dict]:
    return broker_wire.status()["servers"]


@pytest.fixture
def loading(tmp_path) -> Path:
    """The file that holds the broker's starts while it exists; it does not exist until a test makes it."""
    return tmp_path / "loading"


@pytest.fixture
def own_node(node_binary, monkeypatch) -> Iterator[None]:
    """A node under a state root of this test's own, on a short path."""
    home = Path(tempfile.mkdtemp(prefix="ml")).resolve()
    state = home / "node"
    state.mkdir(mode=0o700)
    node_orphans.claim(home)
    node_supervise.point(state, node_binary, node_binary_module.sha256(node_binary))
    monkeypatch.setenv("POOLHOUSE_HOME", str(home))
    node_launch.ensure_node(state, wait_s=120)
    yield
    node_launch.stop_node(state)
    shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
def model(own_node, tmp_path, monkeypatch, loading) -> Iterator[str]:
    """A stand-in model file and this test's own broker daemon to serve it."""
    monkeypatch.delenv(broker_wire.LOCAL_ENV)
    monkeypatch.setenv("LLAMA_CPP_SERVER", str(canned_binary(tmp_path)))
    monkeypatch.setenv("PYTHONPATH", SRC)
    path = tmp_path / "stand-in.gguf"
    path.write_bytes(b"GGUF" + b"\x00" * 64)
    pinned(path)
    daemon = subprocess.Popen([sys.executable, "-c", DAEMON, str(loading)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until(lambda: broker_wire.running() is not None, "the broker answers", 120)   # its pid is not the launcher's under a venv on Windows
        yield str(path)
    finally:
        loading.unlink(missing_ok=True)
        try:
            for each in holding.holds():
                holding.down([each], manager=public.manager_for(), wait_s=10)
            with contextlib.suppress(OSError, ValueError, broker_wire.BrokerError):
                stop_started(servers())
        finally:
            kill_process_tree(daemon.pid)
            daemon.wait(timeout=10)


def test_down_of_the_only_lease_stops_the_server(model):
    served = public.up(model, reason="the only lease")
    assert listening(served.port)

    assert public.down(served.lease) == [served.lease]

    until(lambda: not listening(served.port), "the server stops with its only lease", 15)
    assert servers() == [] and holding.holds() == []


def test_down_leaves_a_server_that_another_lease_holds(model):
    first = public.up(model, reason="one asker")
    second = public.held(model, (0, 0), holding.Terms(sole=True, reason="another asker"))
    assert second.port == first.port and second.lease != first.lease

    public.down(first.lease)

    until(lambda: [len(s["holders"]) for s in servers()] == [1], "one holder is left")
    assert listening(second.port), "the server was taken from the lease that still holds it"

    public.down(second.lease)

    until(lambda: not listening(second.port), "the server stops with its last lease", 15)


def test_down_of_a_lease_whose_server_is_loading_stops_it_once_it_is_up(model, loading):
    loading.touch()
    queued = public.held(model, (0, 0), holding.Terms(wait=False, reason="closed while loading"))
    until(lambda: [s["loading"] for s in servers()] == [True], "the server is loading")

    assert public.down(queued.lease) == [queued.lease]
    loading.unlink()

    until(lambda: not holding.holds() and servers() == [], "the server stops once it is up", 30)
