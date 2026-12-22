"""Device CLI keeps the existing authenticated availability API and targeting."""
from __future__ import annotations

import argparse
import json
import threading
import time

import pytest

from poolhouse import cli
from poolhouse.fleet import device_cli, roster
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.availability import Availability
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.jobs import JobRunner
from poolhouse.http import Server


@pytest.fixture
def device(tmp_path, monkeypatch):
    token = load_or_create_token(tmp_path)
    monkeypatch.setattr(roster, "default_root", lambda: tmp_path)
    runner = JobRunner(tmp_path)
    stopped = []
    monkeypatch.setattr(runner, "stop_running", lambda: stopped.append(True))
    schedule = Availability()
    servers = []

    def start(policy):
        server = Server(("127.0.0.1", 0), make_handler(Daemon(
            runner, tmp_path, token, schedule=schedule, on_paused=policy,
            report=lambda: {})))
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        worker.start()
        servers.append((server, worker))
        return str(server.server_address[1])

    yield start, schedule, stopped
    for server, worker in servers:
        server.shutdown()
        server.server_close()
        worker.join()
    runner.shutdown()


@pytest.mark.parametrize("policy,expected", [("stop", [True]), ("finish", [])])
def test_pause_and_resume_preserve_the_actual_server_running_job_policy(device, policy, expected):
    start, schedule, stopped = device
    port = start(policy)
    assert cli.main(["device", "pause", "--port", port, "--reason", "desk work"]) == 0
    assert schedule.paused and stopped == expected
    assert cli.main(["device", "resume", "--port", port]) == 0
    assert not schedule.paused and stopped == expected


def test_pause_for_a_time_ends_by_itself_and_says_so_as_json(device, capsys):
    start, schedule, _ = device
    port = str(start("finish"))
    assert cli.main(["device", "pause", "--port", port, "--for", "soon-ish"]) == 2
    assert not schedule.paused
    capsys.readouterr()
    before = time.time()
    assert cli.main(["device", "pause", "--port", port, "--for", "2h", "--json"]) == 0
    (said,) = json.loads(capsys.readouterr().out)
    assert said["ok"] and said["is_self"] and "paused until" in said["said"]
    assert 7100 < schedule.paused_until - before < 7300


def test_one_device_and_every_device_are_not_asked_for_at_once(capsys):
    for verb in ("pause", "resume"):
        assert cli.main(["device", verb, "--all", "--name", "larch"]) == 2
    assert "not both" in capsys.readouterr().err


def test_schedule_read_and_named_operations_use_the_same_authenticated_api(device):
    start, schedule, stopped = device
    port = start("stop")
    for operation in ([], ["busy", "mon-fri 09:00-17:00"], ["free", "mon-fri 12:00-13:00"]):
        assert cli.main(["device", "schedule", *operation, "--port", port]) == 0
    assert [window.busy for window in schedule.windows] == [True, False]
    assert cli.main(["device", "schedule", "clear", "--port", port]) == 0
    assert schedule.windows == [] and stopped == []


def test_an_owner_token_this_process_cannot_read_is_not_reported_as_a_daemon_that_never_started(monkeypatch, capsys):
    """A sandbox keeps the token from what an agent starts; starting `poolhouse` would not help there."""
    monkeypatch.setattr(roster, "owner_token", lambda root=None: "")
    assert cli.main(["device", "pause"]) == 2
    assert "sandboxed process" in capsys.readouterr().err


def test_bad_authentication_cannot_change_schedule_or_stop_work(device, tmp_path):
    start, schedule, stopped = device
    port = start("stop")
    (tmp_path / "token").write_text("not-this-daemons-owner-token")
    assert cli.main(["device", "pause", "--port", port]) == 2
    assert not schedule.paused and stopped == []


def test_named_target_is_found_among_the_services_the_node_authorizes(monkeypatch):
    selected = object()
    seen = []
    monkeypatch.setattr(device_cli.Member, "find_one", lambda **kwargs: seen.append(kwargs) or selected)
    args = argparse.Namespace(name="test-device", port=9999)
    assert device_cli._member(args) is selected
    assert seen == [{"name": "test-device"}]
