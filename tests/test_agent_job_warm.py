"""A delegation starts fast without setup: the server it leased stays up for the next one, the prompt every agent_jobs of a lead shares
is the same text and carries no per-request line, and `warm` fills the server's prompt cache before the first task."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import importlib
import socket
import time

import pytest

from poolhouse import (
    agent_job_passes,
    agent_job_record,
    agent_jobs,
    harness,
    harnessing,
    hub,
)
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import cli, holding
from poolhouse.serve.backend import LlamaServerBackend, ServerFailed
from poolhouse.serve.broker import Broker
from poolhouse.serve.manager import ServerManager, serve
from poolhouse.testing.canned import canned_binary
from tests.kit.context import commands_use

pytest_plugins = ["serve_node"]

MIB = 1024 * 1024
iso_env = importlib.import_module("poolhouse.isolation.environment")


def an_agent_job(name: str, lead: str = "claude-lead", edit: bool = False) -> agent_job_record.AgentJob:
    return agent_job_record.AgentJob(name, lead, "board", "read the tests", "/tmp/work", "Qwen3.8-Flash-Next-UD-IQ2_XS", "", "", edit)


def test_the_attribution_line_that_changes_every_request_is_turned_off():
    assert harness.environment("http://127.0.0.1:1", "model")["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "0"
    assert iso_env.OFFLINE["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "0"


@pytest.mark.parametrize("edit", [False, True])
def test_two_agent_jobs_of_one_lead_start_from_the_same_system_prompt_and_differ_in_the_message(edit):
    one, two = an_agent_job("claude-aaaaaa", edit=edit), an_agent_job("claude-bbbbbb", edit=edit)
    assert agent_job_passes.brief_of(one) == agent_job_passes.brief_of(two)
    assert "claude-aaaaaa" not in agent_job_passes.brief_of(one)
    assert one.message() != two.message() and "claude-aaaaaa" in one.message() and "read the tests" in one.message()


def test_an_editing_agent_job_is_told_it_has_no_sandbox_and_one_with_a_branch_who_commits():
    here = an_agent_job("claude-aaaaaa", edit=True)
    brief = agent_job_passes.brief_of(here)
    assert "with no sandbox" in brief and "committed for you" not in brief
    treed = agent_job_passes.brief_of(dataclasses.replace(here, branch="agent/claude-aaaaaa"))
    assert "what you change is committed for you" in treed and "claude-aaaaaa" not in treed


def test_warm_hands_an_agent_job_the_trivial_task_and_nothing_else(monkeypatch):
    seen = []
    monkeypatch.setattr(agent_jobs, "start", lambda args: seen.append(args) or 0)
    assert agent_jobs.warm(argparse.Namespace(model="", edit=False)) == 0
    assert seen[0].task == agent_jobs.WARM_TASK and not hasattr(seen[0], "max_turns") and not seen[0].edit and not seen[0].project
    assert not seen[0].in_place, "`warm --edit` in a checkout would hand the model the checkout itself"


@pytest.fixture
def machine(tmp_path, monkeypatch, serve_leases, named_context):
    binary = canned_binary(tmp_path)
    made = {}

    def manager_for(binary_arg="", build=""):
        if "m" not in made:
            m = ServerManager(LlamaServerBackend(binary=binary), state_file=lease_file())
            m._broker = Broker(m, room=lambda: 65536 * MIB, scan=lambda: [])
            made["m"] = m
        return made["m"]

    commands_use(monkeypatch, manager_for)
    monkeypatch.setattr(hub, "room", lambda: 65536 * MIB)
    monkeypatch.setattr(hub, "total_memory", lambda: 64 * 1024 * MIB)
    yield manager_for()
    for hold in holding.holds():
        holding.down([hold], manager=manager_for(), wait_s=20)
    made["m"].broker.stop_all()
    cli.main(["down", "--orphans"])


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def a_model(tmp_path):
    path = tmp_path / "Qwen3.8-27B-UD-Q4_K_XL.gguf"
    with path.open("wb") as out:
        out.write(b"GGUF" + b"\x00" * 64)
        out.truncate(600 * MIB)
    return str(path)


def test_a_server_an_agent_job_started_is_up_for_the_next_one_and_a_plain_lease_still_ends_with_its_block(machine, tmp_path):
    model = a_model(tmp_path)
    with serve(model, manager=machine, context=4096, keep=True) as kept:
        port = kept.port
    assert listening(port) and port in recorded_servers(lease_file())
    assert cli.main(["down", str(port)]) == 0
    with serve(model, manager=machine, context=4096) as plain:
        gone = plain.port
    deadline = time.monotonic() + 15
    while listening(gone) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not listening(gone)


def test_a_lease_that_only_takes_a_server_already_up_starts_none(machine, tmp_path):
    model = a_model(tmp_path)
    with pytest.raises(ValueError, match="starts none"), agent_job_passes.leased(model, lambda _line: None, adopt_only=True):
        pytest.fail("a server was leased")
    with pytest.raises(ServerFailed, match="starts none"), serve(model, manager=machine, context=4096, adopt_only=True):
        pytest.fail("a server was started")
    assert recorded_servers(lease_file()) == {}
    with serve(model, manager=machine, context=4096, keep=True) as kept:
        port = kept.port
    with serve(model, port=port, manager=machine, context=4096, adopt_only=True) as taken:
        assert (taken.port, taken.adopted) == (port, True)
    assert listening(port)
    assert cli.main(["down", str(port)]) == 0
    with pytest.raises(ServerFailed, match="starts none"), serve(model, port=port, manager=machine, context=4096, adopt_only=True):
        pytest.fail("the server its owner stopped was started again")
    assert not listening(port)


def test_only_a_session_jobs_agent_job_leases_a_server_already_up_and_nothing_else(monkeypatch):
    asked: list[dict] = []

    @contextlib.contextmanager
    def leased(_model, _say, **how):
        asked.append(how)
        raise RuntimeError("the lease was asked for")
        yield

    monkeypatch.setattr(agent_job_passes, "leased", leased)
    monkeypatch.setattr(harnessing, "binary_for", lambda _name, pinned=False: "/bin/true")
    for name, spec in (("claude-plain1", ""), ("claude-job01", "junk-job")):
        rec = dataclasses.replace(an_agent_job(name, edit=True), spec=spec)
        agent_job_record.save(rec)
        with pytest.raises(RuntimeError, match="the lease was asked for"):
            agent_job_passes.converse(rec, None, None, lambda _line: None)
    assert asked == [{}, {"adopt_only": True}]

