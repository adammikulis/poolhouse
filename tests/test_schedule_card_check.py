"""The daily check that frees the card runs `poolhouse-serve down` as the device's own job, which is not a person: a live holder that
is not its own is left running and named, never signalled (docs/serving.md). The servers, holders and broker are real processes of the
test's own, as in test_serve_free_the_card.
"""

from __future__ import annotations

# ruff: noqa: F811  (the fixtures imported from test_serve_down are the tests' arguments)
import os

import pytest
from reservation_kit import Wire
from test_serve_down import (  # noqa: F401  (fixtures)
    machine,
    of_the_broker,
    sleeper,
    weights,
)
from test_serve_free_the_card import a_hold, lease_for

from poolhouse import caller
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.schedule import checks
from poolhouse.serve import cli
from poolhouse.serve.broker import BrokerError
from poolhouse.serve.process import pid_exists

pytest_plugins = ["serve_node", "reservation_kit"]
pytestmark = pytest.mark.usefixtures("serve_leases", "named_context")


def test_the_check_runs_down_as_an_agent_so_a_live_hold_of_another_is_left_alone_and_the_check_names_who_holds_the_card(
        tmp_path, machine, of_the_broker, sleeper, monkeypatch):
    of_the_broker(machine.broker)
    model = weights(tmp_path)
    grant = lease_for(machine, model, sleeper)
    pid = recorded_servers(lease_file())[grant.port]["pid"]
    a_hold(sleeper, grant, model, asked_by={"requester": "another agent", "worktree": "/elsewhere", "branch": "other"})

    def down() -> int:   # `poolhouse-serve down` as the check starts it: with what marks the process an agent's
        monkeypatch.setattr(caller, "marked", lambda env=None: next(iter(checks.AGENT_ENV)))
        return cli.main(["down"])

    state, why = checks.free_card(down=down, wire=Wire(machine.broker, os.getpid()))

    assert state == "failed" and "poolhouse-serve down exit 1" in why, why
    assert f"port {grant.port}" in why and f"held by pid {sleeper.pid}" in why, why
    assert sleeper.poll() is None, "the holder of somebody else's lease was signalled"
    assert pid_exists(pid), "the server of somebody else's lease was stopped"


def test_the_check_starts_down_with_the_environment_of_an_agent_and_not_a_persons():
    seen: dict = {}

    class Job:
        def command(self, argv, *, cwd, env, within):
            seen.update(argv=argv, env=env)
            return 0, ""

    class NoBroker:
        def status(self):
            raise BrokerError("no broker is running")

    assert checks.free_card(run=Job(), wire=NoBroker())[0] == "ok"
    assert seen["argv"][-1] == "down"
    assert caller.marked({"PATH": "/usr/bin", **seen["env"]}), "the process `down` runs in is marked as an agent's"
