"""``poolhouse-serve down`` says a server stopped only when its process has ended, and no stop signals a stored pid that is no
longer the server it was recorded for.

Every server here is a real process: the lease commands' own over a broker in this process, or a sleeper on the record.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys

import pytest

from poolhouse import caller, hub, procscan
from poolhouse.ownership import cmdline_digest, lease_file, recorded_servers
from poolhouse.serve import (
    broker_wire,
    children,
    cli,
    freeing,
    grant,
    holding,
    manager as manager_module,
    public,
    reclaim,
    stopping,
)
from poolhouse.serve.backend import LlamaServerBackend, ServerFailed, ServerInfo, ServerSpec
from poolhouse.serve.broker import Broker, Held
from poolhouse.serve.broker_launch import Launcher
from poolhouse.serve.events import Caller, Growth
from poolhouse.serve.manager import ServerManager
from poolhouse.serve.ports import free_port
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import canned_binary
from poolhouse.testing.registry import record_server
from tests.kit.context import commands_use

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases", "named_context")

MIB = 1024 * 1024
GONE = 999_999_998


@contextlib.contextmanager
def asleep(first: str = ""):
    """A process of this test's own that only sleeps, up once it is yielded."""
    proc = subprocess.Popen([sys.executable, "-c", f"{first}\nimport time; print('up', flush=True); time.sleep(60)"],
                            stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline()
        yield proc
    finally:
        proc.kill()
        proc.wait(timeout=10)
        proc.stdout.close()


@pytest.fixture
def sleeper():
    with asleep() as proc:
        yield proc


@pytest.fixture
def another():
    """A second process: the owner of a record that is not the one calling ``down``."""
    with asleep() as proc:
        yield proc


@pytest.fixture
def deaf():
    """A process that catches a polite stop and goes on, as a lease holder does while the broker has not answered it."""
    with asleep("import signal; signal.signal(signal.SIGTERM, lambda *_: None)") as proc:
        yield proc


def written_for(proc) -> dict:
    """What a record holds to prove its server: the process's start time and command line."""
    return {"started": procscan.started_at(proc.pid), "cmdline": cmdline_digest(proc.pid)}


def of_another(proc, wrong: str) -> dict:
    """A record written for a process that had this pid before ``proc``: its start time or its command line differs."""
    mine = written_for(proc)
    return {**mine, **({"started": mine["started"] - 3600} if wrong == "started" else {"cmdline": "0" * 64})}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    binary = canned_binary(tmp_path)
    manager = ServerManager(LlamaServerBackend(binary=binary), state_file=lease_file())
    manager._broker = Broker(manager, room=lambda: 65536 * MIB, scan=lambda: [])
    commands_use(monkeypatch, lambda binary_arg="", build="": manager)
    monkeypatch.setattr(hub, "room", lambda: 65536 * MIB)
    monkeypatch.setattr(hub, "total_memory", lambda: 64 * 1024 * MIB)
    yield manager
    pids = [entry.get("pid") for entry in recorded_servers(lease_file()).values()]
    for hold in holding.holds():
        holding.down([hold], manager=manager, wait_s=20)
    manager.broker.stop_all()
    for pid in pids:
        if pid and pid != os.getpid():
            kill_process_tree(pid)


def weights(tmp_path):
    model = tmp_path / "Qwen3.8-27B-UD-Q4_K_XL.gguf"
    with model.open("wb") as out:
        out.write(b"GGUF" + b"\x00" * 64)
        out.truncate(600 * MIB)
    return model


def leased(tmp_path, capsys) -> tuple[int, int]:
    """A server taken with ``up``: its port and its process."""
    model = weights(tmp_path)
    assert cli.main(["up", str(model), "--context", "4096", "--binary", "x", "--no-profile", "--no-mtp", "--json"]) == 0
    port = json.loads(capsys.readouterr().out)["port"]
    return port, recorded_servers(lease_file())[port]["pid"]


def test_the_library_down_releases_a_lease_and_names_it(tmp_path, machine, capsys):
    _port, pid = leased(tmp_path, capsys)
    [held] = holding.holds()

    assert public.down(held.id) == [held.id]

    assert not holding.holds() and not procscan.alive(pid)


def test_an_agents_down_says_the_server_was_left_up_for_a_request_in_progress(tmp_path, machine, monkeypatch, capsys):
    monkeypatch.setattr(stopping, "END_WAIT_S", 0.5, raising=False)
    monkeypatch.setattr(caller, "marked", lambda env=None: "claude")
    port, pid = leased(tmp_path, capsys)
    with socket.create_connection(("127.0.0.1", port), timeout=5):   # a request in progress: an agent's down leaves the server up
        code = cli.main(["down", str(port)])
        said = capsys.readouterr().out
        assert procscan.alive(pid)
    assert code == 1 and "server stopped" not in said
    assert "is left running: a request is in progress on it" in said


def test_a_persons_down_stops_a_server_whose_request_never_ends(tmp_path, machine, monkeypatch, capsys):
    monkeypatch.setattr(caller, "marked", lambda env=None: "")
    port, pid = leased(tmp_path, capsys)
    with socket.create_connection(("127.0.0.1", port), timeout=5):   # a request that never ends is no reason to keep the card
        assert cli.main(["down", str(port)]) == 0
    assert not procscan.alive(pid) and f"stopped http://127.0.0.1:{port} (pid {pid})" in capsys.readouterr().out


@pytest.fixture
def of_the_broker(monkeypatch):
    """``of_the_broker(broker, pid)``: the records process ``pid`` (this one unless named) owns are the machine broker's, and
    ``broker`` answers for it through the handler of its socket. The one asking is a person."""
    servers = []

    def stands(broker, pid: int | None = None) -> None:
        server = broker_wire._Server(broker)
        servers.append(server)
        monkeypatch.setattr(caller, "marked", lambda env=None: "")
        monkeypatch.setattr(broker_wire, "running", lambda: pid or os.getpid())
        monkeypatch.setattr(broker_wire, "call", lambda op, *, timeout=30.0, start=True, **fields: server.answer(
            {"token": server.token, "op": op, "pid": os.getpid(), **fields}, connected=lambda: True))

    yield stands
    for server in servers:
        server.server_close()


def a_broker():
    manager = ServerManager(state_file=lease_file())
    manager._broker = Broker(manager, scan=lambda: [])
    return manager._broker


def test_down_ends_a_server_the_broker_does_not_know_and_only_then_says_stopped(of_the_broker, sleeper, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid)
    of_the_broker(a_broker())

    assert cli.main(["down", "--port", str(port)]) == 0

    assert f"stopped http://127.0.0.1:{port} (pid {sleeper.pid})" in capsys.readouterr().out
    assert not procscan.alive(sleeper.pid)


def test_down_removes_the_record_of_a_broker_owner_and_the_brokers_copy_of_it(of_the_broker, sleeper, another, capsys):
    port = free_port()
    entry = record_server(lease_file(), port, pid=sleeper.pid, owner_pid=another.pid, **written_for(sleeper))
    broker = a_broker()
    broker.manager._mine[str(port)] = dict(entry)
    of_the_broker(broker, another.pid)

    assert cli.main(["down", "--port", str(port)]) == 0

    assert not procscan.alive(sleeper.pid)
    broker.manager.save()   # the broker's next write of what it holds
    assert port not in recorded_servers(lease_file())
    capsys.readouterr()
    assert cli.main(["down", "--port", str(port)]) == 1
    assert f"nothing is serving on port {port}" in capsys.readouterr().out


def test_an_agents_down_stops_a_server_whose_only_recorded_holder_is_the_broker_that_owns_it(of_the_broker, monkeypatch, sleeper, another,
                                                                                          capsys):
    # The broker that owns a server's record started it and manages it: it is not a user of it. An agent's `down` counted it as one
    # ("held by lease ... of pid <broker> (recorded owner)") and refused for as long as the broker lived.
    port = free_port()
    entry = record_server(lease_file(), port, pid=sleeper.pid, owner_pid=another.pid, **written_for(sleeper))
    broker = a_broker()
    broker.manager._mine[str(port)] = dict(entry)
    of_the_broker(broker, another.pid)
    monkeypatch.setattr(caller, "marked", lambda env=None: "claude")

    assert cli.main(["down", "--port", str(port)]) == 0

    assert not procscan.alive(sleeper.pid)
    assert "is left running" not in capsys.readouterr().out


@pytest.mark.parametrize("case", [(owner, wrong) for owner in ("broker", "gone") for wrong in ("started", "cmdline")],
                         ids="-".join)
def test_down_never_signals_a_process_the_record_was_not_written_for(of_the_broker, sleeper, another, capsys, case):
    owner, wrong = case
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, owner_pid=another.pid if owner == "broker" else GONE,
                  **of_another(sleeper, wrong))
    of_the_broker(a_broker(), another.pid)

    assert cli.main(["down", "--port", str(port)]) == 0

    assert procscan.alive(sleeper.pid), "an unrelated process was ended"
    assert f"nothing was running on port {port}; removed the record" in capsys.readouterr().out
    assert port not in recorded_servers(lease_file())
    assert cli.main(["down", "--port", str(port)]) == 1
    assert f"nothing is serving on port {port}" in capsys.readouterr().out


def test_down_does_not_say_stopped_when_the_broker_refuses_and_the_recorded_process_has_ended(of_the_broker, monkeypatch, sleeper,
                                                                                              another, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, owner_pid=another.pid)
    sleeper.kill()
    sleeper.wait(timeout=10)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", pid=sleeper.pid, ours=False)
    of_the_broker(broker, another.pid)
    withdrawn = []
    monkeypatch.setattr(freeing, "withdraw", lambda root, which: withdrawn.append(which) or "")

    assert cli.main(["down", "--port", str(port)]) == 2

    said = capsys.readouterr()
    assert f"was not stopped: port {port} was not started through poolhouse" in said.err
    assert "removed the record" not in said.out
    assert not withdrawn and port in recorded_servers(lease_file())


def released(manager, port, pid, monkeypatch):
    manager.broker.drop(ServerInfo(base_url=f"http://127.0.0.1:{port}", port=port, pid=pid, backend="llama.cpp"))


def closed(manager, port, pid, monkeypatch):
    manager._mine[str(port)] = dict(recorded_servers(lease_file())[port])
    manager.broker.stop_all()


def reclaimed(manager, port, pid, monkeypatch):
    manager.reclaim(port)


def idled(manager, port, pid, monkeypatch):
    monkeypatch.setattr(manager_module, "default_manager", lambda: manager)
    assert reclaim._stop(port, recorded_servers(lease_file())[port]) is False


def broker_stopped(manager, port, pid, monkeypatch):
    broker = Broker(manager, scan=lambda: [])
    broker.servers[port] = Held(port=port, model="m.gguf", pid=pid, info=ServerInfo(
        base_url=f"http://127.0.0.1:{port}", port=port, pid=pid, backend="", adopted=True))
    assert broker.stop(port, force=True)["stopped"]


@pytest.mark.parametrize("stop", [released, closed, reclaimed, idled, broker_stopped])
def test_no_stop_signals_a_process_the_record_was_not_written_for(monkeypatch, sleeper, another, stop):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, owner_pid=GONE if stop is idled else another.pid,
                  **of_another(sleeper, "cmdline"))

    stop(ServerManager(state_file=lease_file()), port, sleeper.pid, monkeypatch)

    assert procscan.alive(sleeper.pid), "an unrelated process was ended"
    if stop is not closed:   # a closing manager gives up its own records only
        assert port not in recorded_servers(lease_file()), "a record that proves nothing is forgotten"


@pytest.mark.parametrize("owner", ["gone", "running"])
def test_the_brokers_stop_ends_a_server_only_its_record_names(sleeper, another, owner):
    """`Broker.stop` is the one stop by port: a server nothing holds in the broker is stopped from its record, and one whose
    recorded holder is still running is left until ``force``."""
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, owner_pid=GONE if owner == "gone" else another.pid, **written_for(sleeper))
    broker = a_broker()

    if owner == "running":
        assert not broker.stop(port, "asked")["stopped"]
        assert procscan.alive(sleeper.pid) and port in recorded_servers(lease_file())
    assert broker.stop(port, "asked", force=owner == "running")["stopped"]

    assert not procscan.alive(sleeper.pid) and port not in recorded_servers(lease_file())


def test_escalating_never_signals_a_process_the_record_was_not_written_for(tmp_path, machine, sleeper, another, capsys):
    port, served = leased(tmp_path, capsys)
    try:
        record_server(lease_file(), port, pid=sleeper.pid, owner_pid=another.pid, **of_another(sleeper, "started"))
        spec = ServerSpec(model=weights(tmp_path), port=port, context=4096, parallel=1, slot_save_path=str(tmp_path / "slots"))
        other = ServerManager(machine.backend, state_file=lease_file())   # holds no child: it has only the record's number
        with grant.broker_grant(), contextlib.suppress(ServerFailed):
            Launcher(other).escalate(spec, Growth(add_slots=1, timeout=20), Caller())
        assert procscan.alive(sleeper.pid), "an unrelated process was ended"
    finally:
        kill_process_tree(served)


def waiting_lease(holder) -> holding.Hold:
    """A lease ``up`` took whose holder has asked the broker and has no server yet."""
    hold = holding.Hold(id="abcd0124", shape="s", model="m.gguf", context=512, parallel=1, status="queued",
                        pid=holder.pid, started=procscan.started_at(holder.pid))
    holding.hold_dir().mkdir(parents=True, exist_ok=True)
    holding._write(hold)
    return hold


@pytest.mark.parametrize("loading", [True, False])
def test_releasing_a_lease_with_no_server_yet_says_what_it_leaves(monkeypatch, deaf, capsys, loading):
    broker = a_broker()
    commands_use(monkeypatch, lambda binary_arg="", build="": broker.manager)
    hold = waiting_lease(deaf)
    port = free_port()
    if loading:
        broker.servers[port] = Held(port=port, model="m.gguf", purpose="serve:s", loading=True,
                                    holders={"l": (deaf.pid, "poolhouse-serve up m.gguf")})

    code = cli.main(["down", hold.id])

    said = capsys.readouterr().out
    if loading:
        assert code == 1 and f"its server is still loading on port {port}" in said
        assert procscan.alive(deaf.pid) and holding.holds(), "its holder stays to stop the server once it is up"
    else:
        assert code == 0 and "it was still queued; no server had been started for it" in said
        assert not procscan.alive(deaf.pid) and not holding.holds(), "the holder left the queue"


def test_releasing_a_lease_never_signals_a_process_that_is_not_its_holder(sleeper):
    hold = waiting_lease(sleeper)
    hold.started -= 3600
    holding._write(hold)

    holding.down([hold], manager=a_broker().manager, wait_s=0.2)

    assert procscan.alive(sleeper.pid), "an unrelated process was ended"
    assert not holding.holds()


def test_down_reports_what_the_broker_answered_when_the_server_runs_on(of_the_broker, sleeper, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", pid=sleeper.pid, ours=False)
    of_the_broker(broker)

    assert cli.main(["down", "--port", str(port)]) == 2

    said = capsys.readouterr()
    assert "stopped http" not in said.out
    assert f"is still running (pid {sleeper.pid}): port {port} was not started through poolhouse" in said.err


def test_down_says_stopped_when_the_broker_stopped_it(of_the_broker, sleeper, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", pid=sleeper.pid)
    of_the_broker(broker)

    assert cli.main(["down", "--port", str(port)]) == 0

    assert f"stopped http://127.0.0.1:{port} (pid {sleeper.pid})" in capsys.readouterr().out
    assert not procscan.alive(sleeper.pid)


def test_down_of_a_start_still_loading_says_so(of_the_broker, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=None, pending=True)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", loading=True)
    of_the_broker(broker)

    assert cli.main(["down", "--port", str(port)]) == 2

    assert "is still starting" in capsys.readouterr().err
    assert port in broker.servers


def test_a_broker_does_not_say_it_stopped_a_server_that_is_still_loading():
    broker = a_broker()
    port = free_port()
    broker.servers[port] = Held(port=port, model="m.gguf", loading=True)

    answer = broker.stop(port, force=True)

    assert not answer["stopped"] and "still loading" in answer["why"]
    assert port in broker.servers, "the start is still the broker's to look after"


def test_down_of_a_lease_whose_server_has_no_record_is_not_called_stopped_while_its_port_answers():
    hold = holding.Hold(id="abcd0123", shape="s", model="m.gguf", context=512, parallel=1, status="ready")
    with socket.socket() as answering:
        answering.bind(("127.0.0.1", 0))
        answering.listen()
        hold.port = answering.getsockname()[1]
        [(_, said, ran_on)] = holding.down([hold], manager=a_broker().manager, wait_s=0.2)
    assert ran_on and said == f"something still answers on port {hold.port}, and no record names its process"


@pytest.mark.parametrize("argv", [["--port"], ["--orphans"]])
def test_down_does_not_say_stopped_of_a_process_that_outlived_the_stop(monkeypatch, sleeper, capsys, argv):
    monkeypatch.setattr(stopping, "END_WAIT_S", 0.2, raising=False)
    monkeypatch.setattr(children, "kill_process_tree", lambda *a, **k: [])   # the stop that does not take
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, owner_pid=GONE)

    code = cli.main(["down", *argv, *([str(port)] if argv == ["--port"] else [])])

    said = capsys.readouterr()
    assert code != 0 and "stopped http" not in said.out
    assert f"still running (pid {sleeper.pid})" in said.out + said.err
    assert port in recorded_servers(lease_file()), "a server that runs on stays on the record"
