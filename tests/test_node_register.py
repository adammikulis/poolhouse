"""A new build of Poolhouse.app is launched once through Launch Services before the node runs from it. No sockets, no keychain, nothing launched."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from poolhouse import node_app, node_permission


def record_open(monkeypatch, result: dict | None = None, *, fail: bool = False) -> list[list[str]]:
    """Replace `subprocess.run` in `node_app`: record each command, and write ``result`` where its `--out` says, as the probe would."""
    ran: list[list[str]] = []

    def run(argv, **kwargs):
        ran.append(list(argv))
        if fail:
            raise OSError("no open here")
        if result is not None:
            Path(argv[argv.index("--out") + 1]).write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(node_app.subprocess, "run", run)
    return ran


def test_a_new_build_is_launched_through_launch_services_with_the_probe(monkeypatch, tmp_path):
    ran = record_open(monkeypatch, {"heard_self": True, "sent": 6})
    assert node_app.register(tmp_path / "Poolhouse.app", 9) is True
    (argv,) = ran
    assert argv[:6] == ["open", "-W", "-n", "-a", str(tmp_path / "Poolhouse.app"), "--args"]
    assert argv[6:10] == ["probe", "--seconds", "9", "--out"]


@pytest.mark.parametrize("result", [None, {}, {"heard_self": False, "sent": 6}, {"heard_self": True, "sent": 0}])
def test_a_probe_that_did_not_hear_itself_is_not_registered_but_does_not_stop_the_node(monkeypatch, tmp_path, result):
    record_open(monkeypatch, result)
    assert node_app.register(tmp_path / "Poolhouse.app") is False


def test_a_launch_that_cannot_run_is_said_and_does_not_raise(monkeypatch, tmp_path):
    record_open(monkeypatch, fail=True)
    assert node_app.register(tmp_path / "Poolhouse.app") is False


def test_the_permission_probe_and_the_new_build_launch_use_one_open_command(tmp_path):
    bundle, out = tmp_path / "Poolhouse.app", tmp_path / "o.json"
    assert node_permission.probe_command(bundle, out, 30, ["192.168.2.1"]) == node_app.open_command(
        bundle, ["probe", "--seconds", "30", "--out", str(out), "--member", "192.168.2.1"])


def test_a_rebuilt_bundle_is_launched_before_the_node_runs_from_it_and_a_current_one_is_not(monkeypatch, tmp_path):
    steps: list[str] = []
    executable = tmp_path / "Poolhouse.app" / "Contents" / "MacOS" / node_app.EXECUTABLE
    monkeypatch.setattr(node_app, "executable_path", lambda bundle=None: executable)
    monkeypatch.setattr(node_app, "bundle_path", lambda: tmp_path / "Poolhouse.app")
    monkeypatch.setattr(node_app, "build", lambda binary, **kwargs: steps.append("build") or {})
    monkeypatch.setattr(node_app, "register", lambda *args, **kwargs: steps.append("register") or True)
    monkeypatch.setattr(node_app, "current_source", lambda bundle=None: "old")
    assert node_app.bundled(Path("/r/poolhouse-node"), "new" * 20) == executable
    assert steps == ["build", "register"]
    steps.clear()
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"")
    monkeypatch.setattr(node_app, "current_source", lambda bundle=None: "new" * 20)
    node_app.bundled(Path("/r/poolhouse-node"), "new" * 20)
    assert steps == []


def test_a_hostile_path_is_one_argument_of_the_open_command():
    hostile = "/x/$(touch pwned); `id` | rm -rf y/Poolhouse.app"
    argv = node_app.open_command(Path(hostile), ["probe", "--out", hostile + ".json"])
    assert argv[4] == hostile and argv[-1] == hostile + ".json" and len(argv) == 9
