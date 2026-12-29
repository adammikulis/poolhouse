"""A server that has exited leaves no record behind, whoever leased it, and its holder ends. The processes here are sleepers standing in
for servers (PLUMBING: no model is served or asked), and the holder's grant is given by the test."""

from __future__ import annotations

import subprocess
import sys
import threading
import types

import pytest

from poolhouse.files import write_json
from poolhouse.lock import Busy, only_one
from poolhouse.serve import broker_launch, holding, ledger
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.broker import Broker
from poolhouse.serve.events import Caller, Growth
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


@pytest.fixture
def holder(manager, monkeypatch):
    """A holder of the server on `PORT` over the test's record, granted by the test; ``looked(n)`` waits for ``n`` more of its looks."""
    looks = threading.Semaphore(0)
    stop = threading.Event()
    hold = holding.Hold(id="deadbeef", shape="shape", model="stand-in.gguf", context=4096, parallel=1, status="queued")
    holding._write(hold)
    write_json(holding._request_path(hold.id), {"spec": {"model": "stand-in.gguf"}})
    granted = types.SimpleNamespace(port=PORT, base_url=f"http://127.0.0.1:{PORT}", lease="none", shared=False)
    monkeypatch.setattr(holding, "_await_grant", lambda *_args: granted)
    stopped: list[int] = []
    monkeypatch.setattr(manager.broker, "stop", lambda port, *_a, **_k: stopped.append(port))

    def busy(_url: str) -> bool:
        looks.release()
        return True

    def looked(count: int = 3) -> None:
        while looks.acquire(blocking=False):
            pass
        for _ in range(count):
            assert looks.acquire(timeout=10), "the holder stopped looking at its server"

    thread = threading.Thread(target=holding._hold, args=(hold.id,), kwargs={"manager": manager, "busy": busy, "stop": stop, "tick_s": 0.02},
                              daemon=True)
    yield types.SimpleNamespace(thread=thread, looked=looked, stopped=stopped)
    stop.set()
    thread.join(timeout=10)


def ends(holder) -> None:
    holder.thread.join(timeout=10)
    assert not holder.thread.is_alive(), "the holder still holds a server that has gone"


def test_a_holder_ends_when_its_server_has_gone_and_the_record_with_it(manager, sleeper, holder):
    server, owner = sleeper(), sleeper()
    write_json(manager.state_file, {str(PORT): record(PORT, server.pid, owner.pid)})
    holder.thread.start()
    holder.looked()
    manager.drop_record(PORT, server.pid)   # as the broker's upkeep does, before the holder looks again
    ended(server)
    ends(holder)


def test_a_holder_ends_when_the_server_and_its_record_had_gone_before_it_first_looked(manager, holder):
    write_json(manager.state_file, {})
    holder.thread.start()
    ends(holder)


def test_a_holder_stays_with_its_server_relaunched_on_the_port_under_another_process(manager, sleeper, holder):
    old, new, owner = sleeper(), sleeper(), sleeper()
    write_json(manager.state_file, {str(PORT): record(PORT, old.pid, owner.pid)})
    holder.thread.start()
    holder.looked()
    with only_one(ledger.relaunch_lock(manager.state_file, PORT), announce=str):   # as `escalate` holds it, stop to record
        ended(old)
        holder.looked()   # the record names the process that was stopped
        manager.drop_record(PORT, old.pid)
        holder.looked()   # and then there is none
        write_json(manager.state_file, {str(PORT): record(PORT, new.pid, owner.pid)})
    holder.looked()
    assert holder.thread.is_alive() and holder.stopped == [], "the relaunched server was taken from its holder"
    ended(new)
    ends(holder)


def test_a_relaunch_holds_the_port_against_a_holders_look_from_the_stop_to_the_record(manager, monkeypatch):
    """PLUMBING: every step of the relaunch that would reach a server is a stand-in that only looks at the lock."""
    locked: dict[str, bool] = {}

    def look(step: str) -> None:
        try:
            with only_one(ledger.relaunch_lock(manager.state_file, PORT), wait=False, announce=str):
                locked[step] = False
        except Busy:
            locked[step] = True

    def launch(*_args, **_kwargs):
        look("launch")
        return types.SimpleNamespace(base_url=f"http://127.0.0.1:{PORT}", pid=None), None

    launcher = manager.broker.launcher
    plan = types.SimpleNamespace(mode="split", reason="a test", too_long=[], new_context=4096)
    stand_ins = {"is_healthy": lambda *_a, **_k: True, "slots_on": lambda _run: ([], {}), "plan_for": lambda *_a, **_k: plan,
                 "save_live": lambda *_a: {}, "summarise": lambda *_a, **_k: {}, "restore": lambda *_a, **_k: look("restore")}
    for name, stand_in in stand_ins.items():
        monkeypatch.setattr(broker_launch, name, stand_in)
    monkeypatch.setattr(broker_launch.stopping, "stop_server", lambda *_a, **_k: look("stop"))
    monkeypatch.setattr(launcher, "_launch", launch)
    monkeypatch.setattr(launcher.manager, "record", lambda *_a, **_k: look("record"))

    launcher.escalate(ServerSpec(model="stand-in.gguf", port=PORT, context=4096, parallel=1, slot_save_path="slots"), Growth(1), Caller())

    assert locked == {"stop": True, "launch": True, "record": True, "restore": False}
