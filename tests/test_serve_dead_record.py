"""A server that has exited leaves no record behind, whoever leased it, and its holder ends. The processes here are sleepers standing in
for servers (PLUMBING: no model is served or asked), and the holder's grant is given by the test."""

from __future__ import annotations

import subprocess
import sys
import threading
import types

import pytest

from poolhouse.files import write_json
from poolhouse.serve import holding
from poolhouse.serve.broker import Broker
from poolhouse.serve.manager import ServerManager

PORT = 8123


@pytest.fixture
def sleeper():
    started: list[subprocess.Popen] = []

    def one() -> subprocess.Popen:
        started.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]))
        return started[-1]

    yield one
    for proc in started:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture
def manager(tmp_path):
    made = ServerManager(state_file=tmp_path / "servers.json")
    made._broker = Broker(made, idle_s=3600.0, room=lambda: None, scan=lambda: [])
    return made


def ended(proc: subprocess.Popen) -> None:
    proc.kill()
    proc.wait(timeout=10)


def record(port: int, server: int, owner: int) -> dict:
    return {"port": port, "pid": server, "owner_pid": owner, "model": "stand-in.gguf"}


def test_a_record_of_a_server_that_has_gone_is_dropped_though_whoever_leased_it_runs_on(manager, sleeper):
    gone, live, owner = sleeper(), sleeper(), sleeper()
    kept = record(PORT + 1, live.pid, owner.pid)
    write_json(manager.state_file, {str(PORT): record(PORT, gone.pid, owner.pid), str(PORT + 1): kept})
    ended(gone)

    manager.broker.reap()

    assert manager.load() == {str(PORT + 1): kept}


def test_a_holder_ends_when_its_server_has_gone_and_the_record_with_it(manager, sleeper, monkeypatch):
    server, owner = sleeper(), sleeper()
    write_json(manager.state_file, {str(PORT): record(PORT, server.pid, owner.pid)})
    hold = holding.Hold(id="deadbeef", shape="shape", model="stand-in.gguf", context=4096, parallel=1, status="queued")
    holding._write(hold)
    write_json(holding._request_path(hold.id), {"spec": {"model": "stand-in.gguf"}})
    granted = types.SimpleNamespace(port=PORT, base_url=f"http://127.0.0.1:{PORT}", lease="none", shared=False)
    monkeypatch.setattr(holding, "_await_grant", lambda *_args: granted)
    watching, stop = threading.Event(), threading.Event()

    def busy(_url: str) -> bool:
        watching.set()
        return True

    holder = threading.Thread(target=holding._hold, args=(hold.id,), kwargs={"manager": manager, "busy": busy, "stop": stop, "tick_s": 0.02},
                              daemon=True)
    holder.start()
    try:
        assert watching.wait(10), "the holder never watched its server"
        manager.drop_record(PORT, server.pid)   # as the broker's upkeep does, before the holder looks again
        ended(server)
        holder.join(timeout=10)
        assert not holder.is_alive(), "the holder still holds a server that has gone"
    finally:
        stop.set()
        holder.join(timeout=10)
