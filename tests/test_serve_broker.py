"""The broker: servers are asked for by purpose, shared, queued and reaped -- never taken
from a process that still holds them.

Every server here is a real process bound to a real port (`canned_binary`), and every
holder is a real process whose pid can end.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
from machine_guard import stop_started

from poolhouse import procscan
from poolhouse.fleet import member_leases
from poolhouse.ownership import recorded_servers
from poolhouse.schedule.device import blockers
from poolhouse.serve import LlamaServerBackend, ServerManager, admission, broker_room, node_memory
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.broker import Ask, Broker, BrokerError
from poolhouse.serve.broker_holds import keeping
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import canned_binary
from tests.kit.broker_helpers import ask
from tests.kit.ask_helpers import ask
from tests.model_pins import pinned

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")


@pytest.fixture
def llama_binary(tmp_path):
    return canned_binary(tmp_path)


@pytest.fixture
def broker(tmp_path, llama_binary):
    manager = ServerManager(LlamaServerBackend(binary=llama_binary),
                            state_file=tmp_path / "servers.json")
    made = Broker(manager, idle_s=3600.0, room=lambda: None, scan=lambda: [])
    yield made
    for held in list(made.servers.values()):
        if held.pid and held.ours:
            kill_process_tree(held.pid)


@pytest.fixture
def models(tmp_path):
    out = []
    tag = tmp_path.name  # a model name no concurrently running test serves
    for name in (f"first-M1-{tag}.gguf", f"second-M2-{tag}.gguf"):
        path = tmp_path / name
        path.write_bytes(b"GGUF" + b"\x00" * 64)
        pinned(path)
        out.append(str(path))
    return out


@pytest.fixture
def holders():
    """Processes that stand in for clients: each one's pid holds a lease until it ends."""
    started: list[subprocess.Popen] = []

    def one() -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        started.append(proc)
        return proc

    yield one
    for proc in started:
        proc.kill()
        proc.wait(timeout=10)





def test_test_runners_share_the_machine_s_cores(broker, holders):
    """A second suite gets what the first left, and never nothing."""
    broker.cpus = 8
    first, second = holders(), holders()
    mine = broker.take_cores(first.pid, 8)
    assert mine["cores"] == 8
    theirs = broker.take_cores(second.pid, 8)
    assert theirs["cores"] == 1, "a suite beside a full one must run narrow, not refuse"

    broker.give_back_cores(mine["lease"])
    assert broker.take_cores(second.pid, 4)["cores"] == 4
    assert broker.snapshot()["cores"]["cpus"] == 8


def test_a_dead_runners_cores_go_back(broker, holders):
    broker.cpus = 4
    gone = holders()
    assert broker.take_cores(gone.pid, 4)["cores"] == 4
    gone.kill()
    gone.wait(timeout=10)
    broker.reap()
    assert broker.take_cores(holders().pid, 4)["cores"] == 4


def test_two_asks_for_one_model_share_one_server(broker, models, holders):
    a, b = holders(), holders()
    first = broker.lease(ask(models[0], a.pid), timeout=30)
    second = broker.lease(ask(models[0], b.pid), timeout=30)

    assert second.port == first.port
    assert second.shared and not first.shared
    held = broker.servers[first.port]
    assert {pid for pid, _ in held.holders.values()} == {a.pid, b.pid}
    assert len(broker.servers) == 1


def test_a_conflicting_model_waits_for_the_holder_and_kills_nothing_it_holds(
        broker, models, holders):
    a, b = holders(), holders()
    first = broker.lease(ask(models[0], a.pid), timeout=30)
    first_pid = broker.servers[first.port].pid
    got: dict = {}

    def second() -> None:
        got["grant"] = broker.lease(ask(models[1], b.pid), timeout=30)

    waiter = threading.Thread(target=second)
    waiter.start()
    time.sleep(2.0)

    queue = broker.snapshot()["queue"]
    assert [w["pid"] for w in queue] == [b.pid]
    assert f"pid {a.pid}" in queue[0]["blocked_by"]
    assert procscan.alive(first_pid), "the held server was stopped for a conflicting ask"
    assert "grant" not in got

    broker.release(first.lease)
    waiter.join(timeout=30)
    assert got["grant"].model == models[1]
    assert not broker.snapshot()["queue"]


def test_a_dead_holders_lease_is_reaped_and_the_queue_advances(broker, models, holders):
    a, b = holders(), holders()
    broker.lease(ask(models[0], a.pid), timeout=30)
    got: dict = {}
    waiter = threading.Thread(
        target=lambda: got.setdefault("grant", broker.lease(ask(models[1], b.pid), timeout=30)))
    waiter.start()
    time.sleep(1.0)
    assert "grant" not in got

    a.kill()
    a.wait(timeout=10)
    broker.reap()
    waiter.join(timeout=30)
    assert got["grant"].model == models[1]


def test_a_timed_out_ask_says_who_holds_what_it_wanted(broker, models, holders):
    a, b = holders(), holders()
    broker.lease(ask(models[0], a.pid), timeout=30)
    with pytest.raises(BrokerError, match=f"held by pid {a.pid}"):
        broker.lease(ask(models[1], b.pid), timeout=1.0)


def test_a_queued_ask_waits_out_a_failed_start_on_its_port_rather_than_failing_with_it(broker, models, holders, tmp_path):
    from poolhouse.serve.ports import free_port

    port = free_port()
    with pytest.raises(BrokerError, match="no model file"):
        broker.lease(replace(ask(str(tmp_path / "absent.gguf"), holders().pid), port=port), timeout=30)

    grant = broker.lease(replace(ask(models[0], holders().pid), port=port), timeout=30)

    assert grant.port == port and not broker.queue


def test_an_ask_that_cannot_wait_out_a_failed_start_says_why(broker, models, holders, tmp_path):
    from poolhouse.serve.ports import free_port

    port = free_port()
    with pytest.raises(BrokerError, match="no model file"):
        broker.lease(replace(ask(str(tmp_path / "absent.gguf"), holders().pid), port=port), timeout=30)

    with pytest.raises(BrokerError, match=r"did not come free: .*a start there failed"):
        broker.lease(replace(ask(models[0], holders().pid), port=port), timeout=0.2)


def test_a_holder_switching_its_own_model_is_not_blocked_by_itself(broker, models, holders):
    a = holders()
    broker.lease(ask(models[0], a.pid), timeout=30)
    switched = broker.lease(ask(models[1], a.pid), timeout=5)
    assert switched.model == models[1]
    assert [h.model for h in broker.servers.values()] == [models[1]]


def test_a_held_server_is_not_stopped_on_request_and_a_foreign_one_never(
        broker, models, holders, llama_binary, tmp_path):
    a = holders()
    grant = broker.lease(ask(models[0], a.pid), timeout=30)
    assert broker.stop(grant.port)["stopped"] is False

    from poolhouse.serve.ports import free_port

    port = free_port()
    foreign = subprocess.Popen([str(llama_binary), "--port", str(port), "-m", models[1]])
    try:
        deadline = time.monotonic() + 20
        broker.scan = lambda: _owned_scan(foreign, port, models[1])
        while time.monotonic() < deadline and port not in broker.servers:
            broker.adopt()
            time.sleep(0.2)
        assert port in broker.servers and broker.servers[port].ours is False
        assert broker.servers[port].unmanaged
        assert broker.stop(port)["stopped"] is False
        own = broker.lease(ask(models[1], a.pid, purpose="embed"), timeout=10)
        assert own.port != port and not own.shared, "an unmanaged server is not leased from"
        assert foreign.poll() is None
    finally:
        foreign.kill()
        foreign.wait(timeout=10)


def test_an_idle_server_makes_room_for_all_a_start_takes_not_its_weights_alone(broker, models, holders, monkeypatch, tmp_path):
    """The first server's memory is mostly its prompt cache, and the third fits only if all of it is given back; the held one stays."""
    third = tmp_path / f"third-M3-{tmp_path.name}.gguf"
    third.write_bytes(b"GGUF" + b"\x00" * 64)
    pinned(third)
    cached = {"context": 512, "cache_ram_mb": 4096}
    takes = {name: -(-admission.estimate_bytes(ServerSpec(model=name, **spec)) // admission.MIB)
             for name, spec in ((models[0], cached), (models[1], {"context": 512}), (str(third), cached))}
    for module in (admission, node_memory):   # the records and the node's table are given the same budget
        monkeypatch.setattr(module, "budget_mb", lambda: sum(takes.values()) - 1)
    monkeypatch.setenv(admission.ENV_WAIT, "2")
    broker.room = lambda: node_memory.free_bytes(broker.table)
    a, b = holders(), holders()
    idle = broker.lease(Ask(purpose="first", models=(models[0],), pid=a.pid, spec=cached), timeout=30)
    held = broker.lease(ask(models[1], b.pid, purpose="second"), timeout=30)
    idle_pid = broker.servers[idle.port].pid
    broker.release(idle.lease)

    got = broker.lease(Ask(purpose="third", models=(str(third),), pid=holders().pid, spec=cached), timeout=15)

    assert {held.port, got.port} == set(broker.servers)
    assert not procscan.alive(idle_pid)


def _owned_scan(process, port, model):
    """Supply only this fixture's server through the broker's injected scanner seam."""
    if process.poll() is not None:
        return []
    return [{"pid": process.pid, "port": port, "model": model, "defunct": False,
             "rss": psutil.Process(process.pid).memory_info().rss}]


def _outside(llama_binary, model):
    from poolhouse.client import is_healthy
    from poolhouse.serve.ports import free_port

    port = free_port()
    foreign = subprocess.Popen([str(llama_binary), "--port", str(port), "-m", model])
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not is_healthy(f"http://127.0.0.1:{port}"):
        time.sleep(0.2)
    return port, foreign


def test_a_server_started_outside_the_broker_is_listed_and_not_leased_from(
        broker, models, holders, llama_binary):
    port, foreign = _outside(llama_binary, models[0])
    try:
        broker.scan = lambda: _owned_scan(foreign, port, models[0])
        grant = broker.lease(ask(models[0], holders().pid), timeout=30)
        assert grant.port != port and not grant.shared
        assert broker.servers[port].unmanaged
        assert [s["port"] for s in broker.snapshot()["servers"] if s["unmanaged"]] == [port]
    finally:
        foreign.kill()
        foreign.wait(timeout=10)


def test_an_unmanaged_server_is_shared_when_adoption_is_on_and_it_passes_the_checks(
        broker, models, holders, llama_binary, monkeypatch):
    from poolhouse.serve import unmanaged

    port, foreign = _outside(llama_binary, models[0])
    monkeypatch.setenv(unmanaged.ENV, "auto")
    monkeypatch.setattr(unmanaged, "listener", lambda p: {
        "pid": foreign.pid, "ip": "127.0.0.1", "uid": os.getuid(), "user": "x",
        "exe": "/opt/llama/llama-server", "rss": 123})
    try:
        broker.scan = lambda: _owned_scan(foreign, port, models[0])
        grant = broker.lease(ask(models[0], holders().pid), timeout=30)
        assert grant.port == port and grant.shared
        assert broker.servers[port].ours is False and not broker.servers[port].unmanaged
        broker.release(grant.lease)
        assert broker.reap() == [] and foreign.poll() is None, "adopted servers are never stopped"
    finally:
        foreign.kill()
        foreign.wait(timeout=10)


def test_a_restarted_broker_keeps_a_live_holders_lease(broker, models, holders, llama_binary, tmp_path):
    """A broker starting where another left off must not unload a server whose holder is
    still using it."""
    a = holders()
    first = broker.lease(ask(models[0], a.pid), timeout=30)

    successor = Broker(ServerManager(LlamaServerBackend(binary=llama_binary),
                                     state_file=tmp_path / "servers.json"),
                       idle_s=0.0, room=lambda: None, scan=lambda: [])
    successor.adopt()
    held = successor.servers[first.port]
    assert {pid for pid, _ in held.holders.values()} == {a.pid}
    assert held.purpose == "chat"
    assert not successor.reap(), "a held server was unloaded as idle after the restart"
    assert procscan.alive(held.pid)


def test_a_broker_that_took_over_from_one_that_handed_over_owns_the_server_its_holder_uses(
        broker, models, holders, llama_binary, tmp_path):
    """The broker that leased a server may be gone (it handed over to newer code); a server with a live holder is the
    successor's, not an orphan the next start would stop."""
    from poolhouse.ownership import recorded_servers
    from poolhouse.serve.leases import orphaned

    a = holders()
    first = broker.lease(ask(models[0], a.pid), timeout=30)
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait(timeout=30)
    state = tmp_path / "servers.json"
    records = json.loads(state.read_text(encoding="utf-8"))
    records[str(first.port)]["owner_pid"] = gone.pid
    state.write_text(json.dumps(records), encoding="utf-8")
    assert orphaned(recorded_servers(state)[first.port], strict=True)

    successor = Broker(ServerManager(LlamaServerBackend(binary=llama_binary), state_file=state),
                       idle_s=0.0, room=lambda: None, scan=lambda: [])
    successor.adopt()
    assert recorded_servers(state)[first.port]["owner_pid"] == os.getpid()
    assert not orphaned(recorded_servers(state)[first.port], strict=True)
    assert procscan.alive(successor.servers[first.port].pid)


HANDING_OVER = """
import sys
from pathlib import Path
from poolhouse.serve import LlamaServerBackend, ServerManager
from poolhouse.serve.broker import Ask, Broker
from poolhouse.serve.broker_lifecycle import retire

binary, state, model, holder = sys.argv[1:5]
broker = Broker(ServerManager(LlamaServerBackend(binary=Path(binary)), state_file=Path(state)),
                idle_s=3600.0, room=lambda: None, scan=lambda: [])
grant = broker.lease(Ask(purpose="chat", models=(model,), pid=int(holder), label="holder", spec={"context": 512}), timeout=30)
assert retire(broker, carrying=True)
print(grant.port, broker.servers[grant.port].pid, flush=True)
"""


def test_a_server_survives_the_exit_of_the_broker_that_handed_over(models, holders, llama_binary, tmp_path):
    """A broker that started a server stops it as it exits; one that handed over must not, or the holders lose it and the
    successor finds nothing to take in."""
    holder = holders()
    state = tmp_path / "servers.json"
    done = subprocess.run([sys.executable, "-c", HANDING_OVER, str(llama_binary), str(state), models[0], str(holder.pid)],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    port, pid = (int(word) for word in done.stdout.split())
    try:
        time.sleep(1.0)  # the exit hook has run by now
        assert procscan.alive(pid), "the broker took the server down with it as it exited"
        successor = Broker(ServerManager(LlamaServerBackend(binary=llama_binary), state_file=state),
                           idle_s=3600.0, room=lambda: None, scan=lambda: [])
        successor.adopt()
        assert {p for p, _ in successor.servers[port].holders.values()} == {holder.pid}
    finally:
        kill_process_tree(pid)


def test_a_server_put_up_by_hand_is_held_by_itself_and_never_reaped(
        models, holders, llama_binary, tmp_path):
    """`poolhouse serve up` records the server as its own owner; the broker never stops it."""
    from poolhouse.serve import ServerSpec
    from poolhouse.serve.ports import free_port

    manager = ServerManager(LlamaServerBackend(binary=llama_binary),
                            state_file=tmp_path / "servers.json")
    info = manager.broker.take(ServerSpec(model=models[0], port=free_port(), context=512),
                         roam=False, timeout=30.0, check_flags=False, preflight=False,
                         warmup_request=False)
    manager.broker.detach(info)
    said: list[str] = []
    watcher = Broker(ServerManager(LlamaServerBackend(binary=llama_binary),
                                   state_file=tmp_path / "servers.json"),
                     idle_s=0.0, room=lambda: 0, scan=lambda: [])
    watcher.say = said.append
    try:
        watcher.adopt()
        held = watcher.servers[info.port]
        assert [label for _, label in held.holders.values()] == ["poolhouse serve up"]
        time.sleep(0.05)
        assert watcher.reap() == [] and procscan.alive(info.pid)
        with pytest.raises(BrokerError):
            watcher.lease(ask(models[1], holders().pid), timeout=1.0)
        assert procscan.alive(info.pid), "evicted to make room"
        assert said == []
    finally:
        kill_process_tree(info.pid)


@pytest.mark.parametrize("health", ["answered", "missed"])
def test_a_broker_that_had_not_seen_a_server_put_up_by_hand_does_not_stop_it_when_its_lease_is_let_go(
        models, llama_binary, tmp_path, monkeypatch, health):
    """Its only holder is itself, which only the lease records say: a broker reads them when it takes a server already up."""
    from poolhouse.serve import ServerSpec
    from poolhouse.serve.ports import free_port

    def broker() -> Broker:
        return Broker(ServerManager(LlamaServerBackend(binary=llama_binary), state_file=tmp_path / "servers.json"),
                      room=lambda: 65536 * admission.MIB, scan=lambda: [])

    plain = {"roam": False, "check_flags": False, "preflight": False, "warmup_request": False}
    spec = ServerSpec(model=models[0], port=free_port(), context=512)
    first, other = broker(), broker()
    info = first.take(spec, timeout=30.0, **plain)
    first.detach(info)
    try:
        if health == "missed":   # reading the records passes over a server whose health check goes unanswered
            monkeypatch.setattr("poolhouse.serve.broker.is_healthy", lambda *_given, **_kw: False)
        taken = other.start(spec, timeout=30.0, options=plain)
        assert taken.adopted
        other.drop(taken)
        assert procscan.alive(info.pid)
    finally:
        kill_process_tree(info.pid)


def test_a_server_nobody_holds_is_not_reaped_while_it_is_answering(broker, models, holders):
    a = holders()
    grant = broker.lease(ask(models[0], a.pid), timeout=30)
    broker.release(grant.lease)
    broker.idle_s = 0.0
    said: list[str] = []
    broker.say = said.append
    broker.busy = lambda url: True
    time.sleep(0.05)
    assert broker.reap() == [] and grant.port in broker.servers
    broker.busy = lambda url: False
    time.sleep(0.05)
    assert [h.port for h in broker.reap()] == [grant.port]
    assert said and f"stopping port {grant.port}" in said[0] and "answering nothing" in said[0]


def test_a_lease_waits_out_a_measurement_instead_of_failing(broker, models, holders):
    """The card being measured is a holder like any other: the lease waits for it."""
    from poolhouse.serve.manager import Measuring

    started = broker.launcher.start
    refusals = {"left": 2}

    def measuring_first(spec, **kwargs):
        if refusals["left"]:
            refusals["left"] -= 1
            raise Measuring("the card is being measured by poolhouse-bench (pid 1)")
        return started(spec, **kwargs)

    broker.launcher.start = measuring_first
    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    assert refusals["left"] == 0
    assert grant.model == models[0] and not grant.shared


@pytest.mark.slow
def test_processes_lease_through_the_broker_they_start(tmp_path, llama_binary, models):
    """Real entry point: each client process calls `broker_wire.lease`, which starts the
    machine's broker when none answers. A conflicting ask waits until its holder ends."""
    src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "LLAMA_CPP_SERVER": str(llama_binary),
           "PYTHONPATH": os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH")) if p)}
    client = ("import json, sys, time\n"
              "from poolhouse.serve import broker_wire\n"
              "g = broker_wire.lease('chat', [sys.argv[1]], reason='test', spec={'context': 512}, timeout=60)\n"
              "print(json.dumps(g.as_dict()), flush=True)\n"
              "time.sleep(float(sys.argv[2]))\n")

    def run(model: str, hold: float) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-c", client, model, str(hold)], env=env,
                                stdout=subprocess.PIPE, text=True)

    from poolhouse.serve import broker_wire

    holder = run(models[0], 60)
    sharer = run(models[0], 10)
    try:
        first = json.loads(holder.stdout.readline())
        shared = json.loads(sharer.stdout.readline())
        assert shared["port"] == first["port"]
        held = next(s for s in broker_wire.status()["servers"] if s["port"] == first["port"])
        assert {h["pid"] for h in held["holders"]} == {holder.pid, sharer.pid}

        waiter = run(models[1], 1)
        time.sleep(3.0)
        snapshot = broker_wire.status()
        assert [w["pid"] for w in snapshot["queue"]] == [waiter.pid]
        assert procscan.alive(next(s["pid"] for s in snapshot["servers"]
                               if s["port"] == first["port"]))

        holder.kill()
        holder.wait(timeout=10)
        granted = json.loads(waiter.stdout.readline())
        assert granted["model"] == models[1]
        assert waiter.wait(timeout=30) == 0
    finally:
        for proc in (holder, sharer):
            proc.kill()
            proc.wait(timeout=10)
        record = json.loads(broker_wire.record_path().read_text())
        stop_started(broker_wire.status()["servers"])
        kill_process_tree(record["pid"])


def _broker_process(tmp_path: Path, *extra: str) -> tuple[subprocess.Popen, Path]:
    """``poolhouse serve broker`` as its own process under a state root in ``tmp_path``, once
    its record names it."""
    state = tmp_path / "broker-home"
    src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "POOLHOUSE_HOME": str(state),
           "PYTHONPATH": os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH")) if p)}
    proc = subprocess.Popen([sys.executable, "-m", "poolhouse.serve.cli", "broker", *extra],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    record = state / "broker.json"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            if json.loads(record.read_text()).get("pid") == proc.pid:
                return proc, state
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    proc.kill()
    raise AssertionError(f"the broker did not write its record: {proc.communicate()[0]}")


@pytest.mark.slow
def test_a_broker_with_nothing_to_supervise_exits_on_its_own(tmp_path):
    proc, state = _broker_process(tmp_path, "--quit-after", "2")
    try:
        assert proc.wait(timeout=20) == 0
    finally:
        kill_process_tree(proc.pid)
    assert "nothing to supervise for 2s" in proc.stdout.read()
    assert not (state / "broker.json").exists()


@pytest.mark.slow
def test_a_broker_whose_home_is_removed_exits(tmp_path):
    import shutil

    proc, state = _broker_process(tmp_path)
    try:
        shutil.rmtree(state)
        assert proc.wait(timeout=20) == 0
    finally:
        kill_process_tree(proc.pid)
    assert "its record is gone" in proc.stdout.read()


def test_asking_for_cores_with_no_broker_starts_none():
    from poolhouse import home
    from poolhouse.testing.cores import workers_for

    assert workers_for(3) == 3
    assert not home.state("broker.json").exists()


def test_a_claim_is_supervised_and_nothing_is_not(broker, holders):
    assert not broker.supervising()
    holder = holders()
    broker.claim("gpu", holder.pid, {})
    assert broker.supervising()
    broker.unclaim("gpu", holder.pid)
    assert not broker.supervising()


@pytest.mark.redteam
def test_gpu_claim_and_model_grants_exclude_each_other_concurrently(broker, models, holders):
    model_owner, trainer, next_owner = holders(), holders(), holders()
    first = broker.lease(ask(models[0], model_owner.pid), timeout=10)
    claimed, granted = {}, {}
    claim_thread = threading.Thread(target=lambda: claimed.update(
        broker.claim('gpu-training', trainer.pid, {'purpose': 'native decision'}, timeout=10)))
    claim_thread.start()
    time.sleep(.15)
    assert not claimed and 'gpu-training' not in broker.snapshot()['claims']
    broker.release(first.lease)
    claim_thread.join(timeout=10)
    assert claimed['granted']
    grant_thread = threading.Thread(target=lambda: granted.setdefault(
        'grant', broker.lease(ask(models[1], next_owner.pid, purpose='vision'), timeout=10)))
    grant_thread.start()
    time.sleep(.15)
    assert not granted
    assert len(broker.snapshot()['servers']) == 1
    assert 'GPU held' in broker.snapshot()['queue'][0]['blocked_by']
    broker.unclaim('gpu-training', trainer.pid)
    grant_thread.join(timeout=10)
    assert granted['grant'].model == models[1]


@pytest.mark.redteam
def test_loading_model_placeholder_refuses_gpu_claim(broker, models, holders, monkeypatch):
    entered, resume = threading.Event(), threading.Event()
    native_start = broker._start
    def delayed_start(waiting, placeholder):
        entered.set()
        assert resume.wait(10)
        return native_start(waiting, placeholder)
    monkeypatch.setattr(broker, '_start', delayed_start)
    owner, trainer = holders(), holders()
    granted = {}
    thread = threading.Thread(target=lambda: granted.setdefault(
        'grant', broker.lease(ask(models[0], owner.pid), timeout=10)))
    thread.start()
    try:
        assert entered.wait(5)
        claim = broker.claim('gpu-training', trainer.pid, {}, timeout=.1)
        assert not claim['granted'] and 'gpu-training' not in broker.snapshot()['claims']
    finally:
        resume.set()
        thread.join(timeout=10)
    assert granted['grant'].model == models[0]


@pytest.mark.redteam
def test_direct_native_start_reserves_gpu_until_its_lease_is_recorded(broker, models, holders, monkeypatch):
    from poolhouse.serve import ServerSpec
    from poolhouse.serve.events import Caller
    from poolhouse.serve.ports import free_port

    entered, resume = threading.Event(), threading.Event()
    native_start = broker.launcher.start
    def delayed_start(*args, **kwargs):
        entered.set()
        assert resume.wait(10)
        return native_start(*args, **kwargs)
    monkeypatch.setattr(broker.launcher, 'start', delayed_start)
    owner, trainer = holders(), holders()
    got = {}
    thread = threading.Thread(target=lambda: got.setdefault('server', broker.start(
        ServerSpec(model=models[0], port=free_port(), context=512), Caller(pid=owner.pid), timeout=10)))
    thread.start()
    try:
        assert entered.wait(5)
        assert broker.snapshot()['exclusive_gpu_claims']
        assert not broker.claim('gpu-training', trainer.pid, {}, timeout=.1)['granted']
    finally:
        resume.set()
        thread.join(timeout=10)
    assert got['server'].lease
    broker.drop(got['server'])
    assert broker.claim('gpu-training', trainer.pid, {}, timeout=.1)['granted']
    with pytest.raises(BrokerError, match='GPU held'):
        broker.start(ServerSpec(model=models[1], port=free_port(), context=512),
                     Caller(pid=owner.pid), timeout=.1)
    trainer.kill()
    trainer.wait(timeout=10)
    info = broker.start(ServerSpec(model=models[1], port=free_port(), context=512),
                        Caller(pid=owner.pid), timeout=10)
    assert info.lease


@pytest.mark.redteam
def test_paused_vision_child_releases_its_broker_model_lease(tmp_path, llama_binary, models, monkeypatch):
    from types import SimpleNamespace

    from poolhouse.gym import decision_process
    from poolhouse.gym.simulation import Simulation
    from poolhouse.gym.vision_process import VisionProcess
    from poolhouse.platform import start_process
    from poolhouse.serve import broker_wire

    monkeypatch.setenv('LLAMA_CPP_SERVER', str(llama_binary))
    script = ('import json,time\nfrom poolhouse.serve import broker_wire\n'
              f'g=broker_wire.lease("vision", [{models[0]!r}], spec={{"context":512}}, timeout=20, reason="Paused vision child lease cleanup regression")\n'
              'print(json.dumps({"status":"ready"}),flush=True)\ntime.sleep(120)\n')
    monkeypatch.setattr(decision_process, 'start_process', lambda argv, **kwargs:
                        start_process([sys.executable, '-u', '-c', script], **kwargs))
    child = VisionProcess('camera-model')
    live = Simulation.__new__(Simulation)
    live.decider, live.control_revision = None, 0
    live.state = {'status': 'running'}
    live.perception = SimpleNamespace(close=child.close)
    try:
        deadline = time.monotonic() + 30
        while child.status != 'ready' and time.monotonic() < deadline:
            child.poll()
            time.sleep(.02)
        assert child.status == 'ready', child.error
        before = broker_wire.status()
        assert any(h['pid'] == child.handle.pid for s in before['servers'] for h in s['holders'])
        live.pause()
        assert live.state['status'] == 'paused' and live.perception is None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            after = broker_wire.status()
            if not any(h['pid'] == child.handle.pid for s in after['servers'] for h in s['holders']):
                break
            time.sleep(.05)
        assert not any(h['pid'] == child.handle.pid for s in after['servers'] for h in s['holders'])
    finally:
        child.close()
        path = broker_wire.record_path()
        if path.exists():
            record = json.loads(path.read_text())
            stop_started(broker_wire.status()['servers'])
            kill_process_tree(record['pid'])


def guest_on(broker, holders, model):
    """A server only a guest holds: its owner's lease is let go after another device's use of it was held (`yields`)."""
    owner = holders()
    first = broker.lease(ask(model, owner.pid), timeout=30)
    spec = member_leases._spec(recorded_servers(broker.manager.state_file)[first.port], first.port)
    guest = broker.take(spec, roam=False, adopt_only=True, timeout=10, yields=True, reason="a member")
    broker.release(first.lease)
    [server] = broker.snapshot()["servers"]
    assert [one["lease"] for one in server["holders"]] == [guest.lease] and keeping(server) == []
    return server


@pytest.mark.parametrize("wait_s", [0.0, 10.0])
def test_a_guest_s_hold_never_keeps_the_owner_s_claim_from_the_device(broker, models, holders, wait_s):
    server, trainer = guest_on(broker, holders, models[0]), holders()
    assert blockers(wire=SimpleNamespace(status=broker.snapshot), measuring=lambda: None) == []
    claim = broker.claim("gpu-training", trainer.pid, {"purpose": "the owner's training"}, timeout=wait_s)
    assert claim["granted"], claim
    assert not procscan.alive(server["pid"]) and broker.snapshot()["servers"] == []


def test_a_guest_s_hold_does_not_refuse_the_owner_s_stop(broker, models, holders):
    server = guest_on(broker, holders, models[0])
    assert broker.stop(server["port"], "the owner asked")["stopped"]
    assert not procscan.alive(server["pid"])


def test_a_guest_s_hold_keeps_an_idle_server_from_being_reaped(broker, models, holders):
    server = guest_on(broker, holders, models[0])
    broker.idle_s = 0.0
    broker.reap()
    assert procscan.alive(server["pid"]) and len(broker.snapshot()["servers"]) == 1


def test_a_start_that_needs_the_room_takes_it_from_a_guest(broker, models, holders, monkeypatch):
    server = guest_on(broker, holders, models[0])
    monkeypatch.setattr(broker_room, "need", lambda _ask: 10 << 20)
    broker.room = lambda: 0 if procscan.alive(server["pid"]) else 20 << 20
    monkeypatch.setattr(admission, "entry_mb", lambda _entry: 20)
    owner = holders()
    got = broker.lease(ask(models[1], owner.pid, purpose="vision"), timeout=30)
    assert got.model == models[1] and not procscan.alive(server["pid"])


@pytest.mark.parametrize("borrow", [False, True])
def test_a_request_names_borrow_only_when_it_borrows(broker, models, monkeypatch, borrow):
    """A broker from before the option takes no `borrow` key, and is asked until it hands over."""
    sent: list[dict] = []
    start = broker.start
    monkeypatch.setattr(broker, "start", lambda *given, **kw: sent.append(kw["options"]) or start(*given, **kw))
    from poolhouse.serve.ports import free_port
    broker.drop(broker.take(ServerSpec(model=models[0], port=free_port(), context=512), borrow=borrow, timeout=30.0))
    assert sent[0].get("borrow", "not sent") == (True if borrow else "not sent")
