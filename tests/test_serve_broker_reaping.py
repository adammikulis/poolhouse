"""The broker waits on every server it started, however the server ends, and says how it ended.

A child that has exited and is not waited on stays in the process table as a defunct entry, which a
process scan counts as running compute. Every server here is a real process (`canned_binary`, which
carries the markers and is no model) started by a real manager, and the defunct check looks at the
real process table.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace

import psutil
import pytest
from machine_guard import stop_started

from poolhouse import leasetable
from poolhouse.files import write_json
from poolhouse.platform import end_child, exit_said
from poolhouse.serve import broker_wire, node_memory
from poolhouse.serve.broker import Broker, Held
from poolhouse.serve.process import kill_process_tree
from tests.test_serve_broker import ask, broker, holders, llama_binary, models

__all__ = ["broker", "holders", "llama_binary", "models"]
pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")


def defunct() -> list[int]:
    """The pids of this process's children that have exited and not been waited on."""
    return [one.pid for one in psutil.Process().children() if one.status() == psutil.STATUS_ZOMBIE]


def waitable(pid: int) -> bool:
    """Whether ``pid`` has ended and a wait on it would return now. A process whose threads are still
    exiting shows as defunct before that on Linux, where a wait on it still finds nothing; macOS has
    no ``waitid`` and its defunct status is the wait's."""
    if not hasattr(os, "waitid"):
        return pid in defunct()
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def killed_from_outside(pid: int) -> None:
    """SIGKILL ``pid`` from here, as a person's ``kill -9`` would, and wait until it is a corpse."""
    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while not waitable(pid):
        assert time.monotonic() < deadline, "the killed server never became a corpse"
        time.sleep(0.02)
    assert pid in defunct()


def test_a_server_killed_from_outside_is_waited_on_and_reported_with_its_exit_status(broker, models, holders):
    said: list[str] = []
    broker.say = said.append
    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    pid = broker.servers[grant.port].pid
    killed_from_outside(pid)

    broker.reap()

    assert pid not in defunct() and not psutil.pid_exists(pid)
    assert grant.port not in broker.servers
    assert [(one["pid"], one["code"], one["said"], one["expected"]) for one in broker.snapshot()["exits"]] \
        == [(pid, -signal.SIGKILL, "killed by SIGKILL", False)]
    assert any(f"port {grant.port}" in line and "died on its own" in line and "SIGKILL" in line for line in said)
    assert str(grant.port) not in broker.manager.load(), "the dead server is still on the lease record"


def test_a_server_the_broker_stops_is_waited_on_and_its_exit_status_kept(broker, models, holders):
    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    pid = broker.servers[grant.port].pid

    assert broker.stop(grant.port, force=True)["stopped"]

    assert pid not in defunct() and not psutil.pid_exists(pid)
    assert [(one["pid"], one["said"], one["expected"]) for one in broker.snapshot()["exits"]] \
        == [(pid, "killed by SIGTERM", True)]


def test_a_server_evicted_to_make_room_is_waited_on(broker, models, holders):
    first = broker.lease(ask(models[0], holders().pid), timeout=30)
    pid = broker.servers[first.port].pid
    broker.release(first.lease)

    second = broker.lease(ask(models[1], holders().pid), timeout=30)

    assert second.port != first.port or broker.servers[second.port].pid != pid
    assert pid not in defunct() and not psutil.pid_exists(pid)
    assert [one["pid"] for one in broker.snapshot()["exits"] if one["expected"]] == [pid]


def test_an_idle_server_the_broker_reaps_is_waited_on(broker, models, holders):
    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    pid = broker.servers[grant.port].pid
    broker.release(grant.lease)
    broker.idle_s, broker.busy = 0.0, lambda url: False
    time.sleep(0.05)

    assert [one.port for one in broker.reap()] == [grant.port]

    assert pid not in defunct() and not psutil.pid_exists(pid)
    assert [one["pid"] for one in broker.snapshot()["exits"]] == [pid]


def test_dropping_the_lease_of_a_server_that_already_died_still_waits_on_it(broker, models, holders):
    from poolhouse.serve import ServerSpec
    from poolhouse.serve.ports import free_port

    info = broker.start(ServerSpec(model=models[0], port=free_port(), context=512), timeout=30)
    killed_from_outside(info.pid)
    broker.reap()

    broker.drop(info)

    assert info.pid not in defunct() and not psutil.pid_exists(info.pid)


def test_every_server_a_manager_closes_is_waited_on(broker, models, holders):
    first = broker.lease(ask(models[0], holders().pid), timeout=30)
    second = broker.lease(ask(models[1], holders().pid, purpose="other"), timeout=30)
    pids = [broker.servers[first.port].pid, broker.servers[second.port].pid]

    broker.stop_all()

    assert not set(pids) & set(defunct()) and not any(psutil.pid_exists(pid) for pid in pids)


def test_a_detached_server_that_dies_later_is_still_waited_on(broker, models):
    from poolhouse.serve import ServerSpec
    from poolhouse.serve.ports import free_port

    manager = broker.manager
    info = manager.broker.take(ServerSpec(model=models[0], port=free_port(), context=512), roam=False, timeout=30,
                         check_flags=False, preflight=False, warmup_request=False)
    manager.broker.detach(info)
    manager.broker.stop_all()
    assert psutil.pid_exists(info.pid) and info.pid not in defunct(), "close() stopped a detached server"
    killed_from_outside(info.pid)

    broker.reap()

    assert info.pid not in defunct() and not psutil.pid_exists(info.pid)


def test_ending_a_child_that_ignores_the_request_kills_it_and_waits_for_it(tmp_path):
    stubborn = subprocess.Popen([sys.executable, "-c", (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True)\n"
        "time.sleep(60)")], stdout=subprocess.PIPE, text=True)
    assert stubborn.stdout.readline().strip() == "up"

    code = end_child(stubborn, grace_s=0.3)

    assert code == -signal.SIGKILL and exit_said(code) == "killed by SIGKILL"
    assert stubborn.pid not in defunct() and not psutil.pid_exists(stubborn.pid)


def test_ending_a_child_that_already_exited_returns_its_real_status():
    quick = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
    deadline = time.monotonic() + 10
    while quick.pid not in defunct():
        assert time.monotonic() < deadline
        time.sleep(0.02)

    assert end_child(quick) == 7 and exit_said(7) == "exited with status 7"
    assert quick.pid not in defunct()


def test_a_server_that_never_answers_is_waited_on_when_the_start_gives_up(tmp_path, models):
    """A plain child that binds nothing stands in for a server that hangs while loading."""
    from poolhouse.serve import LlamaServerBackend, ServerFailed, ServerManager, ServerSpec
    from poolhouse.serve.broker import Broker
    from poolhouse.serve.ports import free_port

    silent = tmp_path / "silent-server"
    silent.write_text("#!/bin/sh\nexec sleep 60\n")
    silent.chmod(0o755)
    hanging = Broker(ServerManager(LlamaServerBackend(binary=silent), state_file=tmp_path / "servers.json"),
                     room=lambda: None, scan=lambda: [])
    before = {one.pid for one in psutil.Process().children()}

    with pytest.raises(ServerFailed, match="did not become healthy"):
        hanging.start(ServerSpec(model=models[0], port=free_port(), context=512), timeout=1.0,
                      options={"roam": False, "check_flags": False, "preflight": False, "warmup_request": False})

    assert {one.pid for one in psutil.Process().children()} - before == set(), \
        "the server that never answered, or its watchdog, is still in the process table"


def test_the_queue_view_says_which_servers_died_on_their_own(broker, models, holders, capsys, monkeypatch):
    import argparse

    from poolhouse.serve import broker_cli, broker_wire

    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    killed_from_outside(broker.servers[grant.port].pid)
    broker.reap()
    monkeypatch.setattr(broker_wire, "status", lambda: {**broker.snapshot(), "runtime": {}})

    assert broker_cli.cmd_queue(argparse.Namespace(json=False)) == 0

    assert f"ended :{grant.port}" in capsys.readouterr().out


@pytest.mark.slow
def test_the_machine_s_broker_leaves_no_defunct_server_behind_a_kill_and_reports_it(llama_binary, models,
                                                                                    monkeypatch):
    """The incident: a server killed from outside under a running broker daemon stayed defunct."""
    import json

    from poolhouse.serve import broker_wire

    monkeypatch.setenv("LLAMA_CPP_SERVER", str(llama_binary))
    got = broker_wire.lease("chat", [models[0]], reason="reaping test", spec={"context": 512}, timeout=60)
    daemon = json.loads(broker_wire.record_path().read_text())["pid"]
    try:
        pid = next(one["pid"] for one in broker_wire.status()["servers"] if one["port"] == got.port)
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 20
        while psutil.pid_exists(pid):
            assert time.monotonic() < deadline, f"pid {pid} is still in the process table: nobody waited on it"
            time.sleep(0.1)
        exits = broker_wire.status()["exits"]
        assert [(one["pid"], one["said"], one["expected"]) for one in exits] == [(pid, "killed by SIGKILL", False)]
    finally:
        stop_started(broker_wire.status().get("servers", []))
        kill_process_tree(daemon)



def _table_down(broker, monkeypatch):
    """The node table stops answering: what a broker's adoption met on the machine this was found on."""
    def down(*_args, **_kwargs):
        raise leasetable.TableDown("no node answers and it did not start")
    monkeypatch.setattr(node_memory, "keep", down)
    return lambda: None


def _retiring(broker, _monkeypatch):
    """A retirement being weighed seals the broker, and unseals it when the broker has work after all."""
    broker._retiring = True
    return lambda: setattr(broker, "_retiring", False)


def _node_start_timed_out(broker, monkeypatch):
    """Starting the node outlasts its timeout, which is neither an OSError nor a RuntimeError."""
    def late(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("poolhouse.node_launch ensure", 90)
    monkeypatch.setattr(node_memory, "keep", late)
    return lambda: None


@pytest.mark.parametrize("fault", [_table_down, _retiring, _node_start_timed_out])
def test_the_upkeep_outlives_a_failed_pass_and_drops_the_server_that_died(broker, models, holders, monkeypatch, fault):
    said: list[str] = []
    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    pid = broker.servers[grant.port].pid
    broker.say = said.append
    monkeypatch.setattr(broker_wire, "REAP_EVERY_S", 0.02)
    monkeypatch.setattr(broker_wire, "ADOPT_EVERY_S", 0.0)
    monkeypatch.setattr(broker_wire.runtime_age, "is_older", lambda *_: False)
    server = broker_wire._Server(broker)
    write_json(broker_wire.record_path(), {"pid": os.getpid()})
    done = threading.Event()
    clear = fault(broker, monkeypatch)
    upkeep = threading.Thread(target=broker_wire._upkeep, args=(broker, done, server, 3600.0), daemon=True)
    upkeep.start()
    try:
        deadline = time.monotonic() + 10
        while not any("upkeep" in line for line in said) and upkeep.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        clear()
        os.kill(pid, signal.SIGKILL)
        while grant.port in broker.servers and time.monotonic() < deadline:
            time.sleep(0.02)
        assert grant.port not in broker.servers, "the dead server is still listed"
        assert upkeep.is_alive()
    finally:
        done.set()
        upkeep.join(timeout=10)
        server.server_close()


def test_a_start_that_fails_any_way_leaves_nothing_listed_as_loading(broker, models, holders, tmp_path):
    missing = replace(ask(models[0], holders().pid), options={"backend": {"binary": str(tmp_path / "absent" / "llama-server")}})
    with pytest.raises(Exception, match="llama-server not found"):
        broker.lease(missing, timeout=30)
    assert not broker.servers


@pytest.mark.parametrize("step", ["_in_use", "_stop"])
def test_an_eviction_that_fails_leaves_nothing_loading_and_keeps_the_server_it_did_not_stop(broker, models, holders, monkeypatch, step):
    first = broker.lease(ask(models[0], holders().pid), timeout=30)
    broker.release(first.lease)

    def failed(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("a step of the eviction", 1)

    monkeypatch.setattr(broker, step, failed)
    with pytest.raises(subprocess.TimeoutExpired):
        broker.lease(ask(models[1], holders().pid), timeout=30)
    assert [(port, held.loading) for port, held in broker.servers.items()] == [(first.port, False)]


def test_a_server_that_started_is_granted_when_who_holds_it_cannot_be_written(broker, models, holders, monkeypatch):
    write = broker._write_held

    def full_disk():
        if broker.servers:
            raise OSError("no space left on the device")
        write()

    said: list[str] = []
    broker.say = said.append
    monkeypatch.setattr(broker, "_write_held", full_disk)
    grant = broker.lease(ask(models[0], holders().pid), timeout=30)
    assert not broker.servers[grant.port].loading
    assert any("no space left" in line for line in said)


def test_a_server_nobody_holds_and_nothing_loads_is_not_said_to_be_loading():
    assert Broker._held_said(Held(port=8080, model="m")).endswith("held by nobody")
    assert Broker._held_said(Held(port=8080, model="m", loading=True)).endswith("held by loading")
