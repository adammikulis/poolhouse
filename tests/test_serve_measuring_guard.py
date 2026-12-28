"""A lease will not load a model onto a card somebody else is measuring."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from poolhouse.serve import Measuring, ServerInfo, ServerManager, ServerSpec, free_port
from poolhouse.serve.backend import ServerBackend
from poolhouse.testing.registry import record_server

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")


class _Backend(ServerBackend):
    """Records what it was asked to start; never starts anything."""

    name = "fake"

    def __init__(self) -> None:
        self.started: list[int] = []

    def command(self, spec):
        return []

    def start(self, spec, *, lease, timeout=300.0, **starting):
        self.started.append(spec.port)
        return ServerInfo(base_url=f"http://127.0.0.1:{spec.port}", port=spec.port,
                          pid=4242, backend="fake")

    def stop(self, info, *, grace_s=5.0):
        return None


@pytest.fixture
def stranger():
    """A live process this one did not start and is not descended from."""
    held = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    for _ in range(50):
        if held.poll() is None:
            break
        time.sleep(0.05)
    yield held.pid
    held.kill()
    held.wait(timeout=10)


def _measuring(pid: int, argv: list[str] | None = None) -> None:
    """Write the measuring record and lock for ``pid``."""
    from poolhouse.bench.underway import measuring_file, measuring_lock_file

    measuring_file().parent.mkdir(parents=True, exist_ok=True)
    measuring_lock_file().write_text(f"pid {pid}", encoding="utf-8")
    if argv is not None:
        measuring_file().write_text(
            json.dumps({"pid": pid, "argv": argv, "log": "", "how": {},
                        "started": "2026-01-02T03:04:05"}), encoding="utf-8")


def _spec(model: str = "m.gguf") -> ServerSpec:
    return ServerSpec(model=model, port=free_port(), context=4096)


def test_a_lease_is_refused_while_somebody_else_measures(tmp_path, stranger):
    _measuring(stranger, ["ask", "--model", "m.gguf"])
    backend = _Backend()
    manager = ServerManager(backend=backend, state_file=tmp_path / "servers.json")

    with pytest.raises(Measuring) as why:
        manager.broker.take(_spec(), roam=False, timeout=1.0)

    said = str(why.value)
    assert "the card is being measured by python -m poolhouse.bench ask --model m.gguf" in said
    assert f"(pid {stranger})" in said
    assert "started 2026-01-02T03:04:05" in said
    assert "Wait for it to finish, stop it with 'python -m poolhouse.bench stop', or pass --anyway" \
        in said
    assert backend.started == [], "nothing was loaded onto the card"


def test_a_lock_with_no_record_beside_it_still_refuses(tmp_path, stranger):
    _measuring(stranger)
    manager = ServerManager(backend=_Backend(), state_file=tmp_path / "servers.json")

    with pytest.raises(Measuring, match="wrote no record of itself"):
        manager.broker.take(_spec(), roam=False, timeout=1.0)


def test_anyway_starts_it_regardless(tmp_path, stranger):
    _measuring(stranger, ["ask", "--model", "m.gguf"])
    backend = _Backend()
    manager = ServerManager(backend=backend, state_file=tmp_path / "servers.json")

    info = manager.broker.take(_spec(), roam=False, timeout=1.0, anyway=True)
    assert backend.started == [info.port]


def test_the_measurement_adopts_the_server_it_is_serving_with(tmp_path, stranger,
                                                              monkeypatch):
    _measuring(stranger, ["ask", "--model", "m.gguf"])
    backend = _Backend()
    manager = ServerManager(backend=backend, state_file=tmp_path / "servers.json")
    spec = _spec()
    record_server(tmp_path / "servers.json", spec.port, model="m.gguf")
    monkeypatch.setattr("poolhouse.serve.manager.is_healthy", lambda *a, **k: True)
    monkeypatch.setattr("poolhouse.serve.manager.reported_models", lambda *a, **k: ["m.gguf"])
    monkeypatch.setattr("poolhouse.serve.manager.serving_params", lambda *a, **k: None)

    info = manager.broker.take(spec, roam=False, timeout=1.0)
    assert info.adopted, "a server already up costs the measurement no memory"
    assert backend.started == []


def test_the_process_holding_the_lock_serves_its_own_model(tmp_path):
    _measuring(os.getpid(), ["ask", "--model", "m.gguf"])
    backend = _Backend()
    manager = ServerManager(backend=backend, state_file=tmp_path / "servers.json")

    info = manager.broker.take(_spec(), roam=False, timeout=1.0)
    assert backend.started == [info.port], "the holder is not refused by its own lock"


def _broker(tmp_path, backend):
    from poolhouse.serve.broker import Broker

    manager = ServerManager(backend=backend, state_file=tmp_path / "servers.json")
    return Broker(manager, idle_s=3600.0, room=lambda: None, scan=lambda: [])


def _ask(model: str, pid: int):
    from poolhouse.serve.broker import Ask

    return Ask(purpose="bench", models=(model,), pid=pid, label=f"pid {pid}",
               spec={"context": 512})


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def test_a_broker_does_not_refuse_the_measurement_that_asked(tmp_path, stranger):
    _measuring(stranger, ["sweep", "--serve", "m.gguf"])
    backend = _Backend()
    grant = _broker(tmp_path, backend).lease(_ask("m.gguf", stranger), timeout=5)
    assert backend.started == [grant.port]


def test_a_broker_start_does_not_refuse_the_measurement_that_asked(tmp_path, stranger):
    from poolhouse.serve.events import Caller

    _measuring(stranger, ["sweep", "--serve", "m.gguf"])
    backend = _Backend()
    spec = _spec()
    info = _broker(tmp_path, backend).start(spec, Caller(pid=stranger), options={"roam": False})
    assert backend.started == [info.port]


def test_a_broker_escalation_does_not_refuse_the_measurement_that_asked(tmp_path, stranger):
    from poolhouse.serve.events import Caller, Growth
    from poolhouse.testing.canned import Canned, CannedServer

    server = CannedServer(Canned(served_path="m.gguf", context=4096, slots=1))
    held = _sleeper()
    try:
        record_server(tmp_path / "servers.json", server.port, model="m.gguf", pid=held.pid)
        _measuring(stranger, ["sweep", "--serve", "m.gguf"])
        backend = _Backend()
        spec = ServerSpec(model="m.gguf", port=server.port, context=4096, slot_save_path="slots")
        _broker(tmp_path, backend).escalate(spec, Growth(add_slots=1, room=1), Caller(pid=stranger))
        assert backend.started == [server.port]
    finally:
        server.close()
        held.kill()
        held.wait(timeout=10)


def test_a_broker_does_not_refuse_a_child_of_the_measurement():
    from poolhouse.serve.manager import ASKING, measurement_on_the_card

    child = _sleeper()
    try:
        _measuring(os.getpid(), ["sweep"])
        token = ASKING.set(child.pid)
        try:
            assert measurement_on_the_card() is None
        finally:
            ASKING.reset(token)
    finally:
        child.kill()
        child.wait(timeout=10)


def test_a_broker_still_refuses_for_another_live_measurement(tmp_path, stranger):
    from poolhouse.serve.broker import BrokerError

    other = _sleeper()
    try:
        _measuring(stranger, ["sweep", "--serve", "m.gguf"])
        backend = _Backend()
        with pytest.raises(BrokerError, match="the card is being measured by"):
            _broker(tmp_path, backend).lease(_ask("m.gguf", other.pid), timeout=0.3)
        assert backend.started == []
    finally:
        other.kill()
        other.wait(timeout=10)


def test_a_dead_measurement_does_not_refuse(tmp_path):
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=10)
    holder = _sleeper()
    try:
        _measuring(gone.pid, ["sweep"])
        backend = _Backend()
        grant = _broker(tmp_path, backend).lease(_ask("m.gguf", holder.pid), timeout=5)
        assert backend.started == [grant.port]
    finally:
        holder.kill()
        holder.wait(timeout=10)
