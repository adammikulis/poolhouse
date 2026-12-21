"""One release frees the graphics card: `poolhouse-serve down` and the app's Stop buttons end every lease on a model server of this
machine and stop the server, whoever holds the lease and whether or not its holder still runs, and say what they freed.

Every server is a real process the broker started from the canned binary; every holder is a real process of the test's own. The
broker answers through the handler of its socket (`of_the_broker`), as the machine's broker does for a command in another process.
"""

from __future__ import annotations

# ruff: noqa: F811  (the fixtures imported from test_serve_down are the tests' arguments)
import json
import os
import time
import types

import pytest
from test_serve_down import (  # noqa: F401  (fixtures)
    another,
    deaf,
    machine,
    of_the_broker,
    sleeper,
    weights,
)

from poolhouse import caller, leasetable, procscan
from poolhouse.fleet import serving_routes, ui as ui_module
from poolhouse.fleet.serving import Hosting, Serving
from poolhouse.fleet.ui import UI
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import cli, freeing, holding, provenance
from poolhouse.serve.broker import Ask

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases", "named_context")


def lease_for(manager, model, holder, label="the app", purpose="chat"):
    """A lease taken straight from the broker by the process ``holder``: no `poolhouse-serve up` is behind it."""
    return manager.broker.lease(Ask(purpose=purpose, models=(str(model),), pid=holder.pid, label=label), timeout=60)


@pytest.fixture
def agent(monkeypatch):
    """The one asking is an agent (after `of_the_broker`, which makes it a person)."""
    def asking():
        monkeypatch.setattr(caller, "marked", lambda env=None: "claude")
    return asking


@pytest.fixture
def held(tmp_path, machine, of_the_broker, sleeper):
    """A server held by a lease that only the live broker knows (``sleeper`` stands for the app), and the process serving it."""
    of_the_broker(machine.broker)
    grant = lease_for(machine, weights(tmp_path), sleeper)
    return grant, recorded_servers(lease_file())[grant.port]["pid"]


def servers(manager) -> list[int]:
    return [one["port"] for one in manager.broker.snapshot()["servers"]]


@pytest.mark.parametrize("named", ["model", "port", "lease", "nothing"])
def test_down_frees_a_lease_only_the_live_broker_holds(held, machine, sleeper, capsys, named):
    grant, pid = held
    target = {"model": ["Qwen3.8-27B"], "port": [str(grant.port)], "lease": [grant.lease[:8]], "nothing": []}[named]

    assert cli.main(["down", *target]) == 0

    said = capsys.readouterr().out
    assert f"freed lease {grant.lease[:8]} of pid {sleeper.pid} (the app)" in said
    assert f"stopped http://127.0.0.1:{grant.port} (pid {pid})" in said
    assert not procscan.alive(pid) and servers(machine) == []
    assert grant.port not in recorded_servers(lease_file())


@pytest.mark.parametrize("asker", ["person", "agent"])
def test_down_frees_the_lease_of_a_holder_that_has_ended(held, machine, sleeper, agent, capsys, asker):  # noqa: PLR0913
    grant, pid = held
    sleeper.kill()
    sleeper.wait(timeout=10)
    if asker == "agent":
        agent()

    assert cli.main(["down", "Qwen3.8-27B"]) == 0

    said = capsys.readouterr().out
    assert f"freed lease {grant.lease[:8]} of pid {sleeper.pid} (the app), whose process had ended" in said
    assert not procscan.alive(pid) and servers(machine) == []


def test_an_agent_leaves_a_server_a_live_holder_uses_and_says_who(held, machine, sleeper, agent, capsys):
    grant, pid = held
    agent()

    assert cli.main(["down", str(grant.port)]) != 0

    said = capsys.readouterr()
    assert f"lease {grant.lease} of pid {sleeper.pid} (the app)" in said.out + said.err
    assert procscan.alive(pid) and servers(machine) == [grant.port]


def test_a_person_frees_a_server_a_live_holder_uses_and_the_holder_is_named(held, machine, sleeper, capsys):
    grant, pid = held

    assert cli.main(["down", str(grant.port)]) == 0

    assert f"freed lease {grant.lease[:8]} of pid {sleeper.pid} (the app)" in capsys.readouterr().out
    assert not procscan.alive(pid) and servers(machine) == []


def test_a_bare_down_frees_every_server_of_the_machine_and_no_other_lease(  # noqa: PLR0913
        tmp_path, machine, of_the_broker, sleeper, another, capsys):
    of_the_broker(machine.broker)
    first = lease_for(machine, weights(tmp_path), sleeper, purpose="chat")
    other = tmp_path / "Qwen3.8-0.8B-Q8_0.gguf"
    with other.open("wb") as out:
        out.write(b"GGUF" + b"\x00" * 64)
        out.truncate(600 * 1024 * 1024)
    second = lease_for(machine, other, another, label="an embedder", purpose="embed")
    pids = [recorded_servers(lease_file())[g.port]["pid"] for g in (first, second)]
    table = leasetable.default()
    elsewhere = table.acquire([leasetable.memory(8)], leasetable.Terms(tag="device.elsewhere", pid=another.pid, ttl_s=600, wait=False))
    assert elsewhere["state"] == "held"

    assert cli.main(["down"]) == 0

    said = capsys.readouterr().out
    assert said.count("freed lease") == 2 and "an embedder" in said and "the app" in said
    assert not any(procscan.alive(pid) for pid in pids) and servers(machine) == []
    left = {one["id"]: one for one in table.listing()["leases"]}
    assert left[elsewhere["id"]]["state"] == "held", "a lease of the lease table that is no server of this machine is not touched"


@pytest.mark.parametrize("word, named", [("5000", True), ("5001", False), ("12345678", True), ("deadbeef", False), ("42f0aa11", True)])
def test_a_word_of_digits_is_a_port_only_within_the_port_range(word, named):
    # a lease id's first eight characters are sometimes all digits (about one id in forty); they name the lease, never a port
    leases = [{"lease": "12345678" + "0" * 24, "pid": 1, "label": ""}, {"lease": "42f0aa11" + "0" * 24, "pid": 1, "label": ""}]
    one = freeing._Held(5000, "m.gguf", leases=leases)

    assert one.named(word) is named


def test_down_names_what_is_not_held_instead_of_freeing_everything(held, machine, capsys):
    grant, pid = held

    assert cli.main(["down", "no-such-model"]) == 1

    assert "no lease held for no-such-model" in capsys.readouterr().out
    assert procscan.alive(pid) and servers(machine) == [grant.port]


def the_app(tmp_path, manager):
    """The app's page of this device, hosting through ``manager``, and the registry it announces on."""
    page, beacon = UI(), Serving(tmp_path / "serving.json")
    page.serving, page.hosting = beacon, Hosting(tmp_path, beacon, manager=manager)
    return page, beacon


def test_the_apps_stop_frees_a_server_the_app_never_started(tmp_path, held, machine, sleeper):
    grant, pid = held
    page, beacon = the_app(tmp_path, machine)
    beacon.register(grant.port, ["Qwen3.8-27B-UD-Q4_K_XL.gguf"])

    freed = page.stop_serving(grant.port)

    assert any(f"lease {grant.lease[:8]} of pid {sleeper.pid} (the app)" in line for line in freed)
    assert not procscan.alive(pid) and servers(machine) == []
    assert beacon.all() == []


def test_the_apps_free_the_card_button_asks_for_no_port_and_hears_what_was_freed(tmp_path, held, machine, sleeper):
    grant, pid = held
    page, _beacon = the_app(tmp_path, machine)
    sent = []
    handler = types.SimpleNamespace(path="/ui/serving", method="DELETE", body=lambda: {}, ui=page,
                                    send=lambda code, body: sent.append((code, body)))

    assert serving_routes.route(handler, lambda: True)

    [(code, body)] = sent
    assert code == 200 and body["running"] == []
    assert any(f"lease {grant.lease[:8]}" in line for line in body["freed"]), json.dumps(body)
    assert not procscan.alive(pid) and servers(machine) == []


def test_a_bare_down_leaves_a_server_poolhouse_did_not_start_and_says_so(of_the_broker, machine, sleeper, capsys):
    from poolhouse.serve.ports import free_port
    from poolhouse.testing.registry import record_server

    of_the_broker(machine.broker)
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, unmanaged=True)

    assert cli.main(["down"]) == 1

    said = capsys.readouterr()
    assert "poolhouse does not stop it" in said.out and "error" not in said.err
    assert procscan.alive(sleeper.pid)


def test_the_apps_stop_frees_a_server_held_through_the_apps_own_broker(tmp_path, machine, sleeper, monkeypatch):
    # No machine broker answers: the app leased through the broker of its own process, which is the one holding the server.
    monkeypatch.setattr(caller, "marked", lambda env=None: "")
    grant = lease_for(machine, weights(tmp_path), sleeper)
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    page, _beacon = the_app(tmp_path, machine)

    freed = page.stop_serving(grant.port)

    assert any(f"lease {grant.lease[:8]} of pid {sleeper.pid} (the app)" in line for line in freed), freed
    assert not procscan.alive(pid) and servers(machine) == []


def a_hold(holder, grant, model, *, asked_by):
    """The record `poolhouse-serve up` leaves for a holder that is another process of its own: ready, on ``grant``'s server."""
    hold = holding.Hold(id="beef0123", shape="s", model=str(model), context=4096, parallel=1, status="ready", pid=holder.pid,
                        started=procscan.started_at(holder.pid), port=grant.port, lease=grant.lease, why=asked_by)
    holding.hold_dir().mkdir(parents=True, exist_ok=True)
    holding._write(hold)
    return hold


def test_an_agents_bare_down_never_signals_the_holder_of_a_hold_it_did_not_take(  # noqa: PLR0913
        tmp_path, machine, of_the_broker, sleeper, agent, capsys):
    of_the_broker(machine.broker)
    model = weights(tmp_path)
    grant = lease_for(machine, model, sleeper)
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    a_hold(sleeper, grant, model, asked_by={"requester": "another agent", "worktree": "/elsewhere", "branch": "other"})
    agent()

    assert cli.main(["down"]) == 1

    said = capsys.readouterr()
    assert "beef0123" in said.out and str(sleeper.pid) in said.out and "an agent's down leaves it" in said.out
    assert sleeper.poll() is None, "the holder of somebody else's lease was signalled"
    assert procscan.alive(pid) and servers(machine) == [grant.port]
    assert [one.id for one in holding.holds()] == ["beef0123"]


def test_the_apps_request_waits_a_bounded_time_for_a_holder_that_will_not_end(
        tmp_path, machine, of_the_broker, deaf, monkeypatch):
    monkeypatch.setattr(ui_module, "STOP_WAIT_S", 0.5)
    of_the_broker(machine.broker)
    model = weights(tmp_path)
    grant = lease_for(machine, model, deaf)
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    a_hold(deaf, grant, model, asked_by={})   # a holder that catches a polite stop and goes on, as one does while the broker has not answered it
    page, _beacon = the_app(tmp_path, machine)
    began = time.monotonic()

    page.stop_serving(0)

    assert time.monotonic() - began < 8, "the request waited for the holder as long as `holding.down` would"
    assert not procscan.alive(pid) and servers(machine) == [], "the server is freed whether or not its holder ended"


def test_an_agents_down_releases_a_hold_it_took_in_another_command(  # noqa: PLR0913
        tmp_path, machine, of_the_broker, sleeper, agent, capsys):
    of_the_broker(machine.broker)
    model = weights(tmp_path)
    grant = lease_for(machine, model, sleeper)
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    a_hold(sleeper, grant, model, asked_by=provenance.observe(os.getpid(), provenance.asked()))   # as this caller's own `up` wrote it
    agent()

    assert cli.main(["down", "Qwen3.8-27B"]) == 0

    assert "released lease beef0123" in capsys.readouterr().out
    assert sleeper.wait(timeout=10) is not None and not procscan.alive(pid) and servers(machine) == []


def lease_claimed(manager, model, holder, claim, label="agent job"):
    """A lease a holder process took from the broker, saying who it works for (`provenance.asked`'s `claim`)."""
    return manager.broker.lease(Ask(purpose="chat", models=(str(model),), pid=holder.pid, label=label, claim=claim), timeout=60)


@pytest.fixture
def in_session(monkeypatch):
    """The caller is an agent of the harness session `abc-123`: every process it starts says the same session."""
    for name in (*caller.SESSION_VARS, "POOLHOUSE_WORKSPACE_AGENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POOLHOUSE_SESSION_ID", "abc-123")
    assert provenance.asked()["requester"] == "session abc-123", "a process of a session says which one it works for"


def test_an_agents_down_frees_the_server_its_own_task_holds(  # noqa: PLR0913
        tmp_path, machine, of_the_broker, sleeper, agent, in_session, capsys):
    """The agent started the server through `poolhouse job`: the lease is its task's, a process of its own that runs on, in a worktree
    of its own, under another program's name, and the agent's `down` frees it."""
    of_the_broker(machine.broker)
    grant = lease_claimed(machine, weights(tmp_path), sleeper,
                          {"requester": "session abc-123", "program": "poolhouse.agent_job_run",
                           "origin": {"worktree": "/the/task/own/tree", "branch": "agent/task-1"}})
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    agent()

    assert cli.main(["down", str(grant.port)]) == 0

    said = capsys.readouterr().out
    assert f"freed lease {grant.lease[:8]} of pid {sleeper.pid} (agent job)" in said
    assert not procscan.alive(pid) and servers(machine) == []


def test_an_agents_down_leaves_the_server_another_agents_task_holds(  # noqa: PLR0913
        tmp_path, machine, of_the_broker, sleeper, agent, in_session, capsys):
    of_the_broker(machine.broker)
    grant = lease_claimed(machine, weights(tmp_path), sleeper,
                          {"requester": "session other-9", "program": "poolhouse.agent_job_run"})
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    agent()

    assert cli.main(["down", str(grant.port)]) != 0

    said = capsys.readouterr()
    assert f"lease {grant.lease} of pid {sleeper.pid} (agent job)" in said.out + said.err
    assert procscan.alive(pid) and servers(machine) == [grant.port] and sleeper.poll() is None
