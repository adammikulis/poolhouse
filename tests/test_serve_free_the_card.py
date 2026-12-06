"""One release frees the graphics card: `poolhouse-serve down` and the app's Stop buttons end every lease on a model server of this
machine and stop the server, whoever holds the lease and whether or not its holder still runs, and say what they freed.

Every server is a real process the broker started from the canned binary; every holder is a real process of the test's own. The
broker answers through the handler of its socket (`of_the_broker`), as the machine's broker does for a command in another process.
"""

from __future__ import annotations

# ruff: noqa: F811  (the fixtures imported from test_serve_down are the tests' arguments)
import json
import types

import pytest
from test_serve_down import (  # noqa: F401  (fixtures)
    another,
    machine,
    of_the_broker,
    sleeper,
    weights,
)

from poolhouse import caller, leasetable
from poolhouse.fleet import serving_routes
from poolhouse.fleet.serving import Hosting, Serving
from poolhouse.fleet.ui import UI
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import cli
from poolhouse.serve.broker import Ask
from poolhouse.serve.process import pid_exists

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
    assert not pid_exists(pid) and servers(machine) == []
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
    assert not pid_exists(pid) and servers(machine) == []


def test_an_agent_leaves_a_server_a_live_holder_uses_and_says_who(held, machine, sleeper, agent, capsys):
    grant, pid = held
    agent()

    assert cli.main(["down", str(grant.port)]) != 0

    said = capsys.readouterr()
    assert f"lease {grant.lease} of pid {sleeper.pid} (the app)" in said.out + said.err
    assert pid_exists(pid) and servers(machine) == [grant.port]


def test_a_person_frees_a_server_a_live_holder_uses_and_the_holder_is_named(held, machine, sleeper, capsys):
    grant, pid = held

    assert cli.main(["down", str(grant.port)]) == 0

    assert f"freed lease {grant.lease[:8]} of pid {sleeper.pid} (the app)" in capsys.readouterr().out
    assert not pid_exists(pid) and servers(machine) == []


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
    assert not any(pid_exists(pid) for pid in pids) and servers(machine) == []
    left = {one["id"]: one for one in table.listing()["leases"]}
    assert left[elsewhere["id"]]["state"] == "held", "a lease of the lease table that is no server of this machine is not touched"


def test_down_names_what_is_not_held_instead_of_freeing_everything(held, machine, capsys):
    grant, pid = held

    assert cli.main(["down", "no-such-model"]) == 1

    assert "no lease held for no-such-model" in capsys.readouterr().out
    assert pid_exists(pid) and servers(machine) == [grant.port]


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
    assert not pid_exists(pid) and servers(machine) == []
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
    assert not pid_exists(pid) and servers(machine) == []


def test_a_bare_down_leaves_a_server_poolhouse_did_not_start_and_says_so(of_the_broker, machine, sleeper, capsys):
    from poolhouse.serve.ports import free_port
    from poolhouse.testing.registry import record_server

    of_the_broker(machine.broker)
    port = free_port()
    record_server(lease_file(), port, pid=sleeper.pid, unmanaged=True)

    assert cli.main(["down"]) == 1

    said = capsys.readouterr()
    assert "poolhouse does not stop it" in said.out and "error" not in said.err
    assert pid_exists(sleeper.pid)


def test_the_apps_stop_frees_a_server_held_through_the_apps_own_broker(tmp_path, machine, sleeper, monkeypatch):
    # No machine broker answers: the app leased through the broker of its own process, which is the one holding the server.
    monkeypatch.setattr(caller, "marked", lambda env=None: "")
    grant = lease_for(machine, weights(tmp_path), sleeper)
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    page, _beacon = the_app(tmp_path, machine)

    freed = page.stop_serving(grant.port)

    assert any(f"lease {grant.lease[:8]} of pid {sleeper.pid} (the app)" in line for line in freed), freed
    assert not pid_exists(pid) and servers(machine) == []
