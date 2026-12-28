"""The public pool command uses the node-backed pool API."""

import json
import tomllib
from pathlib import Path

import pytest

from poolhouse import errors
from poolhouse.cli.registry import ROUTED


def test_pool_entrypoint_uses_node_command():
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    scripts = tomllib.loads(project.read_text())["project"]["scripts"]
    assert "poolhouse-pool" not in scripts and ROUTED["pool"] == "poolhouse.pool_cli:main"


def test_join_preserves_pending_result(monkeypatch, capsys):
    from poolhouse import pool_cli

    calls = []
    def join(host, code, **kwargs):
        calls.append((host, code, kwargs))
        return {"state": "pending", "request": "request-one"}
    monkeypatch.setattr(pool_cli.pool, "join", join)
    assert pool_cli.main(["join", "join-code", "--host", "device.invalid", "--port", "7449", "--json"]) == 0
    assert calls == [("device.invalid", "join-code", {"port": 7449, "fingerprint": ""})]
    assert json.loads(capsys.readouterr().out) == {"state": "pending", "request": "request-one"}


def test_remove_uses_node_pool_api(monkeypatch, capsys):
    from poolhouse import pool_cli

    calls = []
    monkeypatch.setattr(pool_cli.pool, "remove", lambda name: calls.append(name) or {"status": "revoked"})
    assert pool_cli.main(["remove", "device-one", "--json"]) == 0
    assert calls == ["device-one"]
    assert json.loads(capsys.readouterr().out) == {"status": "revoked"}


def test_node_refusal_does_not_create_a_pool(monkeypatch, capsys):
    from poolhouse import pool_cli

    def unavailable():
        raise errors.NotRunning("The pool node is unavailable.")
    monkeypatch.setattr(pool_cli.pool, "status", unavailable)
    assert pool_cli.main(["status", "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "The pool node is unavailable."}


def test_leave_uses_registered_node_session(monkeypatch, capsys):
    from poolhouse import pool_cli

    calls = []
    class Session:
        token = "session-token"
    monkeypatch.setattr(pool_cli.pool._node, "session", Session)
    monkeypatch.setattr(pool_cli.pool._node, "call", lambda method, **kwargs: calls.append((method, kwargs)) or {"state": "pending"})
    assert pool_cli.main(["leave", "--json"]) == 0
    assert calls == [("pool_leave", {"token": "session-token"})]
    assert json.loads(capsys.readouterr().out) == {"state": "pending"}


def test_there_is_no_command_that_asks_for_a_sync(capsys):
    """The node syncs by itself, and the command that asked it to was refused to every member."""
    from poolhouse import pool_cli

    with pytest.raises(SystemExit) as ended:
        pool_cli.parser().parse_args(["sync"])
    assert ended.value.code == 2 and "invalid choice" in capsys.readouterr().err


def test_file_and_installation_commands_run_in_the_onboard_module(monkeypatch):
    from poolhouse import pool_cli

    calls = []
    monkeypatch.setattr(pool_cli, "run_service", lambda args: calls.append(args.cmd) or 0)
    assert pool_cli.main(["bootstrap", "--share", "files", "--json"]) == 0
    assert pool_cli.main(["share", "--dir", "files", "--json"]) == 0
    assert calls == ["bootstrap", "share"]


@pytest.mark.parametrize("verb", ["plan", "pause", "resume"])
def test_placement_and_pauses_are_not_membership_commands(verb, capsys):
    from poolhouse import pool_cli

    with pytest.raises(SystemExit):
        pool_cli.parser().parse_args([verb])
    assert "invalid choice" in capsys.readouterr().err


def test_serve_plan_with_users_places_models_across_the_pool(monkeypatch, capsys):
    from poolhouse.fleet import compute_cli
    from poolhouse.serve import cli

    calls = []
    monkeypatch.setattr(compute_cli, "cmd_plan", lambda args: calls.append((args.users, args.context, args.apply)) or 3)
    assert cli.main(["plan", "--users", "2", "--context", "4096", "--apply"]) == 3
    assert calls == [(2, 4096, True)]
    for wrong in (["plan", "--users", "2"], ["plan", "model.gguf", "--users", "2", "--context", "4096"], ["plan"]):
        assert cli.main(wrong) == 2
    assert calls == [(2, 4096, True)] and "--context" in capsys.readouterr().err
