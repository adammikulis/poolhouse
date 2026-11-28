"""``poolhouse-serve down`` says a server stopped only when its process has ended.

Every server here is a real process: the lease commands' own over a broker in this process, or a sleeper on the record.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys

import pytest

from poolhouse import hub
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import broker_wire, children, cli, holding, ops, public, stopping
from poolhouse.serve.backend import LlamaServerBackend
from poolhouse.serve.broker import Broker, Held
from poolhouse.serve.manager import ServerManager
from poolhouse.serve.ports import free_port
from poolhouse.serve.process import kill_process_tree, pid_exists
from poolhouse.testing.canned import canned_binary
from poolhouse.testing.registry import record_server

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases", "named_context")

MIB = 1024 * 1024


@pytest.fixture
def sleeper():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait(timeout=10)


@pytest.fixture
def machine(tmp_path, monkeypatch):
    binary = canned_binary(tmp_path)
    manager = ServerManager(LlamaServerBackend(binary=binary), state_file=lease_file())
    manager._broker = Broker(manager, room=lambda: 65536 * MIB, scan=lambda: [])
    monkeypatch.setattr(ops, "manager_for", lambda binary_arg="", build="": manager)
    monkeypatch.setattr(hub, "room", lambda: 65536 * MIB)
    monkeypatch.setattr(hub, "total_memory", lambda: 64 * 1024 * MIB)
    yield manager
    pids = [entry.get("pid") for entry in recorded_servers(lease_file()).values()]
    for hold in holding.holds():
        holding.down([hold], manager=manager, wait_s=20)
    manager.stop_all()
    for pid in pids:
        if pid and pid != os.getpid():
            kill_process_tree(pid)


def leased(tmp_path, capsys) -> tuple[int, int]:
    """A server taken with ``up``: its port and its process."""
    model = tmp_path / "Qwen3.8-27B-UD-Q4_K_XL.gguf"
    with model.open("wb") as out:
        out.write(b"GGUF" + b"\x00" * 64)
        out.truncate(600 * MIB)
    assert cli.main(["up", str(model), "--context", "4096", "--binary", "x", "--no-profile", "--no-mtp", "--json"]) == 0
    port = json.loads(capsys.readouterr().out)["port"]
    return port, recorded_servers(lease_file())[port]["pid"]


def test_the_library_down_releases_a_lease_and_names_it(tmp_path, machine, capsys):
    _port, pid = leased(tmp_path, capsys)
    [held] = holding.holds()

    assert public.down(held.id) == [held.id]

    assert not holding.holds() and not pid_exists(pid)


def test_down_of_a_lease_says_still_running_when_the_server_was_left_up(tmp_path, machine, monkeypatch, capsys):
    monkeypatch.setattr(stopping, "END_WAIT_S", 0.5, raising=False)
    port, pid = leased(tmp_path, capsys)
    with socket.create_connection(("127.0.0.1", port), timeout=5):   # a request in progress: the broker leaves the server up
        code = cli.main(["down", str(port)])
        said = capsys.readouterr().out
        assert pid_exists(pid)
    assert code == 1 and "server stopped" not in said
    assert f"still running (pid {pid}): a request is in progress on it" in said


def of_the_broker(monkeypatch, broker):
    """The records this process owns are the machine broker's, and ``broker`` answers for it as its socket does."""
    monkeypatch.setattr(broker_wire, "running", os.getpid)
    monkeypatch.setattr(broker_wire, "stop", lambda port, *, force=False: {"ok": True, **broker.stop(port, force=force)})


def a_broker():
    return Broker(ServerManager(state_file=lease_file()), scan=lambda: [])


def test_down_ends_a_server_the_broker_does_not_know_and_only_then_says_stopped(monkeypatch, sleeper, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid)
    of_the_broker(monkeypatch, a_broker())

    assert cli.main(["down", "--port", str(port)]) == 0

    assert f"stopped http://127.0.0.1:{port} (pid {sleeper.pid})" in capsys.readouterr().out
    assert not pid_exists(sleeper.pid)


def test_down_reports_what_the_broker_answered_when_the_server_runs_on(monkeypatch, sleeper, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", pid=sleeper.pid, ours=False)
    of_the_broker(monkeypatch, broker)

    assert cli.main(["down", "--port", str(port)]) == 2

    said = capsys.readouterr()
    assert "stopped http" not in said.out
    assert f"is still running (pid {sleeper.pid}): port {port} was not started through poolhouse" in said.err


def test_down_says_stopped_when_the_broker_stopped_it(monkeypatch, sleeper, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", pid=sleeper.pid)
    of_the_broker(monkeypatch, broker)

    assert cli.main(["down", "--port", str(port)]) == 0

    assert f"stopped http://127.0.0.1:{port} (pid {sleeper.pid})" in capsys.readouterr().out
    assert not pid_exists(sleeper.pid)


def test_down_of_a_start_still_loading_says_so(monkeypatch, capsys):
    port = free_port()
    record_server(lease_file(), port, pid=None, pending=True)
    broker = a_broker()
    broker.servers[port] = Held(port=port, model="m.gguf", loading=True)
    of_the_broker(monkeypatch, broker)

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
    record_server(lease_file(), port, pid=sleeper.pid, owner_pid=999_999_998)

    code = cli.main(["down", *argv, *([str(port)] if argv == ["--port"] else [])])

    said = capsys.readouterr()
    assert code != 0 and "stopped http" not in said.out
    assert f"still running (pid {sleeper.pid})" in said.out + said.err
    assert port in recorded_servers(lease_file()), "a server that runs on stays on the record"
