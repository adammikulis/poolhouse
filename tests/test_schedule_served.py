"""The daily checks that use the device, on one that already serves a model: the agent job round trip takes that server through
the broker's lease, the check that needs it empty says so by itself, and both wait their turn behind other work with a bound.

The servers are real processes and the broker and its leases are real. PLUMBING ONLY: each server is the canned protocol server
(`poolhouse.testing.canned`), which marks every reply `[CANNED RESPONSE, NOT A MODEL]`, and the stand-in for `poolhouse job` asks no
model (schedule_kit).
"""

# ruff: noqa: F811  (the fixtures imported from other tests are these tests' arguments)
from __future__ import annotations

from pathlib import Path

import pytest
from reservation_kit import Wire
from test_agent_job_warm import a_model, listening, machine  # noqa: F401 - machine is a fixture
from test_schedule import (  # noqa: F401 - unboxed is the fixture these tests use
    ME,
    an_agent_job_step,
    job_file,
    unboxed,
)
from test_schedule_runner import Clock, drive

from poolhouse import agent_job_passes, agent_job_record, harnessing, schedule_record as record
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.schedule import checks, cli, device, execute
from poolhouse.serve import broker_holds, cli as serve_cli, reclaim
from poolhouse.serve.backend import ServerSpec
from poolhouse.serve.broker import Ask, Broker
from poolhouse.serve.manager import serve
from poolhouse.serve.ports import free_port
from poolhouse.testing.canned import Canned, canned_server

pytest_plugins = ["serve_node", "reservation_kit", "schedule_kit", "node_kit"]
pytestmark = [pytest.mark.usefixtures("serve_leases", "unboxed"), pytest.mark.slow]
SLOT = 64_000
"""Tokens a slot of the server up: what a slot holds of four on a 256,000 context, under a coding session's minimum. The canned server
reports its whole context as one slot's, so it is served as one slot of this size."""
EMPTY = next(one.name for one in checks.CHECKS if one.alone)
"""The check that needs the device empty."""


def small_installed() -> list:
    return [type("Installed", (), {"path": Path("/models/small.gguf"), "format": "gguf", "size_bytes": 1})()]


@pytest.fixture
def up(machine, tmp_path):
    """``(model, port)``: a server with a slot of `SLOT` tokens left up, as `poolhouse serve up` leaves one."""
    model = a_model(tmp_path)
    with serve(model, manager=machine, context=SLOT, keep=True) as kept:
        port = kept.port
    yield model, port
    assert serve_cli.main(["down", str(port)]) == 0


@pytest.fixture
def words(monkeypatch, agent_job_command) -> list:
    """The words of each `poolhouse job` command a check made."""
    said: list = []
    stand = execute._own
    monkeypatch.setattr(execute, "_own", lambda module, *given: said.append(given) or stand(module, *given))
    monkeypatch.setattr(agent_job_record, "state_of", lambda _name: ("done", ""))
    return said


def test_the_round_trip_takes_the_served_model_as_it_stands_and_leaves_the_server_alone(workspace_node, tmp_path, up, words):
    model, port = up
    before = recorded_servers(lease_file())
    run, step = an_agent_job_step(tmp_path, lambda: "")
    state, why = checks.agent_round_trip(run, step, models=small_installed, turn=checks.Turn(claimed=lambda: []))
    assert state == "ok", why
    [start] = [given for given in words if given[0] == "start"]
    assert f"--model={model}" in start and "--served" in start, start
    assert recorded_servers(lease_file()) == before and listening(port)


def test_a_slot_under_a_coding_sessions_minimum_carries_an_agent_job_that_only_takes_the_server_up(up):
    model, port = up
    pid = recorded_servers(lease_file())[port]["pid"]
    with pytest.raises(ValueError, match="starts none"), agent_job_passes.leased(model, lambda _line: None, adopt_only=True):
        pytest.fail("a coding session took a slot under its minimum")
    with agent_job_passes.leased(model, lambda _line: None, adopt_only=True, min_window=harnessing.PROMPT_WINDOW) as (url, config, _found):
        assert url.endswith(f":{port}") and config.serving.slot_context == SLOT
    assert listening(port) and recorded_servers(lease_file())[port]["pid"] == pid and len(recorded_servers(lease_file())) == 1


@pytest.mark.parametrize("released_by", ["the broker that granted it", "its successor"])
def test_letting_go_of_a_borrowed_lease_stops_nothing_even_when_nobody_else_holds_the_server(machine, tmp_path, released_by):
    model = a_model(tmp_path)
    info = machine.broker.take(ServerSpec(model=model, port=free_port(), context=SLOT))
    assert machine.broker.release(info.lease), "the server stays up, idle and held by nobody"
    taken = machine.broker.take(ServerSpec(model=model, port=info.port, context=SLOT), adopt_only=True, borrow=True)
    assert taken.adopted
    broker = machine.broker
    if released_by == "its successor":
        broker = Broker(machine, scan=lambda: [])
        broker.adopt()
    broker.drop(taken)
    assert listening(info.port)
    assert serve_cli.main(["down", str(info.port)]) == 0


def test_the_round_trip_waits_its_turn_behind_work_on_the_device_and_says_when_it_could_not_have_it(workspace_node, tmp_path, up, words):
    run, step = an_agent_job_step(tmp_path, lambda: "")
    held = ["the device is claimed: a bench (pid 1)"]
    turns = iter([held, held, []])
    state, why = checks.agent_round_trip(run, step, models=small_installed, turn=checks.Turn(claimed=lambda: next(turns), look_s=0.01))
    assert state == "ok", why
    assert [given[0] for given in words].count("start") == 1
    soon = {"wait_s": 0.05, "look_s": 0.01}
    state, why = checks.agent_round_trip(run, step, models=small_installed, turn=checks.Turn(claimed=lambda: held, **soon))
    assert state == "skipped" and "a bench" in why and "turn" in why, why
    state, why = checks.agent_round_trip(run, step, models=small_installed,
                                         turn=checks.Turn(claimed=lambda: [], full=lambda _url: True, **soon))
    assert state == "skipped" and "every slot" in why, why
    assert [given[0] for given in words].count("start") == 1, "a check that had no turn started nothing"


def test_a_server_is_full_only_when_every_slot_of_it_is_processing():
    with canned_server(Canned(slots=2)) as server:
        assert reclaim.all_busy(server.base_url) is False
        server.slots[0]["is_processing"] = True
        assert reclaim.all_busy(server.base_url) is False
        server.slots[1]["is_processing"] = True
        assert reclaim.all_busy(server.base_url) is True


def a_job_of_both(tmp_path, clock: Clock) -> record.Record:
    return cli.add_job(job_file(tmp_path, f"check {EMPTY}\ncheck agent-round-trip\n"), cli.Asked(clock.now - 1, clock.now + 600, name="served-checks"),
                       identity=ME, cwd=tmp_path, begin=lambda _job: None)


def stand_in_checks(monkeypatch, ran: list) -> None:
    """The round trip answers ok and `down` is counted, so what is under test is when each check runs."""
    monkeypatch.setattr(checks, "CHECKS", tuple(
        checks.Check(one.name, one.flow, one.job, one.alone,
                     (lambda _run, _step: ran.append("round-trip") or ("ok", "answered")) if one.name == "agent-round-trip"
                     else (lambda _run, _step: ran.append(EMPTY) or ("ok", "down left nothing")))
        for one in checks.CHECKS))


def test_a_served_model_skips_only_the_check_that_needs_the_device_empty_and_nothing_stops_it(tmp_path, monkeypatch, device_broker):
    broker, process = device_broker
    model = tmp_path / "plumbing.gguf"
    model.write_bytes(b"GGUF")
    granted = broker.lease(Ask(purpose="chat", models=(str(model),), pid=process().pid, label="a chat"), timeout=60.0)
    ran: list = []
    stand_in_checks(monkeypatch, ran)
    clock = Clock()
    made = a_job_of_both(tmp_path, clock)
    assert drive(made, broker, clock) == "done", record.load(made.id).why
    free, trip = record.results(record.load(made.id).current)
    assert free["state"] == "skipped" and EMPTY in free["why"] and f"port {granted.port}" in free["why"], free
    assert "a chat" in free["why"], free
    assert (trip["state"], ran) == ("ok", ["round-trip"])
    assert granted.port in broker.servers and broker_holds.JOB_CLAIM not in broker.claims
    assert clock.slept == 0, "a server up is not waited for: it stays up"


def test_the_check_that_needs_the_device_empty_waits_its_turn_behind_work_and_then_runs(tmp_path, monkeypatch, device_broker):
    broker, process = device_broker
    worker = process()
    assert Wire(broker, worker.pid).claim(broker_holds.GPU_CLAIM, {"purpose": "a training run"})["granted"]
    ran: list = []
    stand_in_checks(monkeypatch, ran)
    clock, seen = Clock(), []

    def sleep(seconds: float) -> None:
        seen.append(record.load(made.id).state)
        clock.now += seconds
        clock.slept += seconds
        if clock.slept >= 60:
            Wire(broker, worker.pid).unclaim(broker_holds.GPU_CLAIM)

    clock.sleep = sleep
    made = a_job_of_both(tmp_path, clock)
    assert drive(made, broker, clock) == "done", record.load(made.id).why
    assert [one["state"] for one in record.results(record.load(made.id).current)] == ["ok", "ok"]
    assert ran == [EMPTY, "round-trip"] and 60 <= clock.slept < 120, clock.slept
    assert set(seen) == {"running"}, f"the job starts at its time and its check is what waits: {seen}"


def test_the_check_that_needs_the_device_empty_gives_up_after_its_bound_and_says_who_has_the_device(tmp_path, monkeypatch, device_broker):
    broker, process = device_broker
    assert Wire(broker, process().pid).claim(broker_holds.GPU_CLAIM, {"purpose": "a training run"})["granted"]
    ran: list = []
    stand_in_checks(monkeypatch, ran)
    clock = Clock()

    def sleep(seconds: float) -> None:
        clock.now += 600   # ten minutes a look: the bound is hours
        clock.slept += 600

    clock.sleep = sleep
    made = a_job_of_both(tmp_path, clock)
    assert drive(made, broker, clock) == "done", record.load(made.id).why
    free, trip = record.results(record.load(made.id).current)
    assert free["state"] == "skipped" and "a training run" in free["why"], free
    assert trip["state"] == "ok" and ran == ["round-trip"]
    assert device.STEP_WAIT_S <= clock.slept <= device.STEP_WAIT_S + 600, clock.slept
