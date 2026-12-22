"""`poolhouse runtime restart-host`: the running host is replaced by the selected runtime, gracefully or not at all.

Host branch tests use the verified Runtime descriptor seam and real loopback HTTP health.
One replacement integration retains real immutable runtime building, verification and selection;
the deployment suite separately drives build, smoke, recovery and rollback.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_runtime_deploy import builder, commit, plan_for, world  # noqa: F401

from poolhouse import runtime, runtime_cli, runtime_deploy, runtime_host, runtime_launchers
from poolhouse.fleet import daemon_control, daemon_service, handover
from poolhouse.http import Server
from tests.kit import launchers

pytestmark = pytest.mark.slow
pytest_plugins = ["node_kit"]
OLD = "0" * 40


class Host:
    """A stand-in daemon: answers /health with the commit it runs and, when it has one, its launcher-control instance."""

    def __init__(self, commit_id: str, control: str = "a" * 32) -> None:
        chosen = runtime.available()
        prefix = chosen.prefix if chosen else Path("/unselected")
        self.say = {"commit": commit_id, "name": "host", **({"launcher_control": control} if control else {}),
                    "runtime_prefix_digest": hashlib.sha256(str(prefix.resolve()).encode()).hexdigest()}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(outer.say).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def host():
    made = []

    def start(commit_id=OLD, **kw):
        made.append(Host(commit_id, **kw))
        return made[-1]

    yield start
    for one in made:
        one.stop()


@pytest.fixture
def installed_runtime(world):  # noqa: F811
    repo, launchers, _ = world
    head = commit(repo, "a")
    outcome = runtime_deploy.ensure(plan_for(repo, launchers), builder=builder())
    assert outcome.action == "switched"
    chosen = runtime.available()
    assert chosen is not None and chosen.commit == head and chosen.python.is_file()
    return chosen


@pytest.fixture
def selected_runtime(tmp_path, monkeypatch):
    """Supply the verified descriptor consumed by restart, without rebuilding a wheel."""
    prefix = tmp_path / "selected-runtime"
    prefix.mkdir()
    chosen = runtime.Runtime(prefix, "1" * 40, "0.1.0", runtime.identity())
    monkeypatch.setattr(runtime, "available", lambda: chosen)
    return chosen


class Spawner:
    def __init__(self, serving=None, becomes=""):
        self.calls, self.serving, self.becomes = [], serving, becomes

    def __call__(self, module, argv, *, log):
        self.calls.append((module, list(argv), Path(log)))
        if self.serving is not None and self.becomes:
            self.serving.say["commit"] = self.becomes
            self.serving.say["launcher_control"] = "b" * 32


def test_no_selected_runtime_means_nothing_to_restart_onto(host, monkeypatch):
    monkeypatch.setattr(runtime, "available", lambda: None)
    spawn = Spawner()
    out = runtime_host.restart(host().port, Path("/r"), seams=runtime_host.Seams(spawn=spawn))
    assert out.action == "failed" and "no verified runtime" in out.detail and not spawn.calls


def test_a_host_that_is_not_running_is_left_for_the_next_start_to_pick_the_runtime(selected_runtime):
    spawn = Spawner()
    free = Host(OLD)
    port = free.port
    free.stop()
    out = runtime_host.restart(port, Path("/r"), seams=runtime_host.Seams(spawn=spawn))
    assert (out.action, out.commit) == ("not-running", selected_runtime.commit) and not spawn.calls


def test_a_host_already_on_the_selected_runtime_is_not_restarted_unless_forced(selected_runtime, host):
    running, spawn = host(selected_runtime.commit), Spawner()
    assert runtime_host.restart(running.port, Path("/r"), seams=runtime_host.Seams(spawn=spawn)).action == "current" and not spawn.calls
    assert runtime_host.restart(running.port, Path("/r"), seams=runtime_host.Seams(spawn=spawn), force=True, wait_s=0).action == "restarting"
    assert len(spawn.calls) == 1


def test_a_host_with_no_launcher_control_is_refused_and_never_signalled(selected_runtime, host):
    running, spawn = host(control=""), Spawner()
    out = runtime_host.restart(running.port, Path("/r"), seams=runtime_host.Seams(spawn=spawn))
    assert out.action == "failed" and "predates" in out.detail and "Poolhouse" in out.detail and not spawn.calls


def test_a_behind_host_is_replaced_through_the_job_preserving_restart_on_its_port_and_root(installed_runtime, host):
    assert runtime.available() == installed_runtime
    running = host()
    spawn = Spawner(serving=running, becomes=installed_runtime.commit)
    out = runtime_host.restart(running.port, Path("/the/root"), seams=runtime_host.Seams(spawn=spawn), wait_s=10)
    assert (out.action, out.commit) == ("restarted", installed_runtime.commit)
    [(module, argv, log)] = spawn.calls
    assert module == "poolhouse.fleet.launch"
    assert argv == ["--restart", "--no-browser", "--port", str(running.port), "--root", "/the/root"]
    assert log == runtime.directory() / "restart.log"

    assert runtime.available() == installed_runtime

def test_a_restart_from_software_that_is_not_installed_says_the_host_is_not_bound(selected_runtime, host, monkeypatch):
    from poolhouse import runtime_identity

    (selected_runtime.prefix / "bin").mkdir()
    (selected_runtime.prefix / "bin" / "python").symlink_to(sys.executable)
    monkeypatch.setattr(runtime_identity, "_mac", lambda: True)
    running = host()
    spawn = Spawner(serving=running, becomes=selected_runtime.commit)
    out = runtime_host.restart(running.port, Path("/r"), seams=runtime_host.Seams(spawn=spawn), wait_s=10)
    assert out.action == "restarted"
    assert "NOT bound to the Poolhouse executable" in out.detail and "poolhouse runtime ensure" in out.detail


def test_a_restart_process_that_ends_before_the_host_answers_is_reported_with_how_it_ended_and_what_answers(selected_runtime, host):
    running = host()
    ended = SimpleNamespace(poll=lambda: 0)
    spawn = lambda *a, **k: ended  # noqa: E731 - the process that ended without the new host answering
    out = runtime_host.restart(running.port, Path("/r"), seams=runtime_host.Seams(spawn=spawn), wait_s=30)
    assert out.action == "failed" and "exited with status 0" in out.detail, "a clean end is still an end without the new host"
    assert f"port {running.port} is answered by commit" in out.detail, "what is left on the port is said"


def test_a_replacement_that_does_not_show_up_is_reported_not_forced(selected_runtime, host):
    running, spawn = host(), Spawner()
    out = runtime_host.restart(running.port, Path("/r"), seams=runtime_host.Seams(spawn=spawn), wait_s=1)
    assert out.action == "failed" and "still runs" in out.detail and len(spawn.calls) == 1


def test_a_held_port_that_missed_the_health_probe_is_not_called_not_running(selected_runtime):
    import socket
    spawn = Spawner()
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(4)
        seams = runtime_host.Seams(spawn=spawn, health=lambda _port: None)
        out = runtime_host.restart(silent.getsockname()[1], Path("/r"), seams=seams)
    assert out.action == "failed" and "holds port" in out.detail and not spawn.calls


def test_forced_same_commit_restart_waits_for_new_generation_and_selected_prefix(selected_runtime, host, monkeypatch):
    chosen = runtime.available()
    selected = hashlib.sha256(str(chosen.prefix.resolve()).encode()).hexdigest()
    old = {"commit": selected_runtime.commit, "launcher_control": "a" * 32, "runtime_prefix_digest": selected}
    replacement = {**old, "launcher_control": "b" * 32}
    replies = iter([old, old, None, replacement])
    seen = []
    def health(_port):
        value = next(replies)
        seen.append(value)
        return value
    clock = [0.0]
    monkeypatch.setattr(runtime_host, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    spawn = Spawner()
    result = runtime_host.restart(12345, Path("/r"), seams=runtime_host.Seams(spawn=spawn, health=health), force=True, wait_s=2)
    assert result.action == "restarted"
    assert seen == [old, old, None, replacement]
    assert len(spawn.calls) == 1


@pytest.mark.parametrize('change', [
    {'launcher_control': 'a' * 32}, {'launcher_control': None}, {'launcher_control': 'not-a-generation'},
    {'runtime_prefix_digest': None}, {'runtime_prefix_digest': 'e' * 64},
    {'commit': 'e' * 40}, {'commit': 'f' * 8}, {'commit': 'f' * 40 + ' (dirty)'},
])
def test_wait_never_accepts_stale_or_unproven_replacement(change, monkeypatch):
    target = runtime_host._Target('f' * 40, 'd' * 64, 'a' * 32)
    replacement = {'commit': 'f' * 40, 'runtime_prefix_digest': 'd' * 64, 'launcher_control': 'b' * 32, **change}
    clock = [0.0]
    monkeypatch.setattr(runtime_host, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    assert not runtime_host._waited(12345, target, 0.5, lambda _port: replacement)
    assert clock[0] == 0.5


def test_daemon_health_proves_its_actual_interpreter_prefix_without_exposing_path(monkeypatch):
    import sys

    from poolhouse.fleet import daemon

    state = SimpleNamespace(base_report=lambda: {}, labels=[], bench_host=SimpleNamespace(report=lambda: {}),
                            control=SimpleNamespace(instance='a' * 32), heard=[])
    monkeypatch.setattr(daemon.updating, 'state', lambda: {})
    monkeypatch.setattr(daemon.autostart_check, 'state_word', lambda: 'off')
    health = daemon.DaemonRuntime.report(state)
    assert health['runtime_prefix_digest'] == hashlib.sha256(str(Path(sys.prefix).resolve()).encode()).hexdigest()
    assert str(Path(sys.prefix)) not in json.dumps(health)


class Unit:
    """The service manager's unit of an installed host: starting it makes the stand-in host answer."""

    label = "com.poolhouse.traind"

    def __init__(self, commit_id: str) -> None:
        self.timing, self.started, self.commit, self.ended = daemon_service.Timing(), 0, commit_id, False

    def stopped_on_purpose(self) -> bool:
        return self.ended

    def allow_battery(self) -> bool:
        return False

    def start(self) -> bool:
        self.started += 1
        return True

    def health(self, _port):
        return {"commit": self.commit, "launcher_control": "b" * 32} if self.started else None

    def seams(self) -> runtime_host.Seams:
        return runtime_host.Seams(spawn=Spawner(), health=self.health, held=lambda _port: False, unit=lambda _port, _root: self)


def test_an_installed_host_that_stopped_is_started_again_and_a_running_one_is_left(selected_runtime, tmp_path):
    unit = Unit(selected_runtime.commit)
    said = runtime_host.keep_running(8770, tmp_path, seams=unit.seams())
    assert unit.started == 1 and "asked com.poolhouse.traind to start it" in said
    assert runtime_host.keep_running(8770, tmp_path, seams=unit.seams()) == "" and unit.started == 1


def test_a_host_a_person_ended_is_left_stopped(selected_runtime, tmp_path):
    unit = Unit(selected_runtime.commit)
    unit.ended = True
    said = runtime_host.keep_running(8770, tmp_path, seams=unit.seams())
    assert unit.started == 0 and "left stopped" in said


def test_a_host_is_not_started_while_a_restart_holds_the_handover_claim(selected_runtime, tmp_path):
    unit = Unit(selected_runtime.commit)
    with handover.claim(tmp_path, 8770):
        assert runtime_host.keep_running(8770, tmp_path, seams=unit.seams()) == ""
    assert unit.started == 0


@pytest.mark.parametrize(("result", "ended"), [("267014", True), ("1", False), ("267009", False)])
def test_windows_tells_a_unit_a_person_ended_from_one_that_failed(result, ended):
    row = ",".join(f'"{word}"' for word in ("HOST", "task", "N/A", "Ready", "Interactive only", "today", result))
    backend = SimpleNamespace(platform="win32", unit_state=lambda label: [label], runner=lambda _argv: (0, row))
    assert daemon_service.Service(backend, "com.poolhouse.traind").stopped_on_purpose() is ended


def test_restart_host_starts_the_installed_host_that_is_not_running(selected_runtime, tmp_path):
    unit = Unit(selected_runtime.commit)
    out = runtime_host.restart(8770, tmp_path, seams=unit.seams())
    assert (out.action, out.commit, unit.started) == ("restarted", selected_runtime.commit, 1)


def test_every_ensure_sees_that_the_installed_host_runs(monkeypatch, capsys):
    monkeypatch.setattr(runtime_cli, "_updated", lambda _args: 0)
    monkeypatch.setattr(runtime_cli, "_repair_checkout_environments", lambda _args: None)
    monkeypatch.setattr(runtime_host, "keep_running", lambda _port, _root: "host         was not running")
    assert runtime_cli._ensure(SimpleNamespace(hook_refresh=False, automatic_from="")) == 0
    assert "was not running" in capsys.readouterr().out


class Stopped:
    """PLUMBING ONLY: the control plane of a host, which answers until it is stopped and again once its unit or a spawn starts it."""

    def __init__(self, host=None, *, unit_starts=True):
        self.host, self.unit_starts, self.asked, self.spawned = host, unit_starts, [], []
        self.unit, self.back = Unit("a" * 40), False

    def health(self, _port):
        if self.host is not None and self.host.poll() is None:
            return {"commit": "old", "launcher_control": "a" * 32}
        if self.back or (self.unit_starts and self.unit.started):
            return {"commit": "a" * 40, "launcher_control": "b" * 32}
        return None

    def spawn(self, module, argv, **_kwargs):
        self.spawned.append(module)
        self.back = True

    def stop(self, *_args, **_kwargs):
        self.asked.append("stop")
        launchers.stop(self.host)
        return {}

    def seams(self, **more):
        return runtime_host.Seams(spawn=self.spawn, health=self.health, held=lambda _port: False,
                                  unit=lambda _port, _root: self.unit, stop=self.stop,
                                  guard=lambda argv: self.asked.append("guard"), **more)


def swapped(tmp_path, target):
    new = tmp_path / "new.tmp"
    new.write_bytes(b"MZ new")
    runtime.protect(new)
    runtime_launchers.replace_files({target: new})


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to rename a file a process holds open")
@pytest.mark.parametrize("refused", [False, True])
def test_a_host_that_holds_its_launcher_is_stopped_for_the_swap_and_started_again(tmp_path, monkeypatch, refused):
    """A host of an earlier build reads metadata with its launcher on sys.path and holds the file: the real lock, with stand-ins
    (PLUMBING ONLY) for the host's control plane and its unit."""
    runtime.protect(tmp_path)
    monkeypatch.setattr(daemon_control, "owns", lambda _root, _port, _running: True)
    with launchers.running(tmp_path, "poolhouse-traind") as (target, host):
        runtime.protect(target)
        stopped = Stopped(host)
        seams = stopped.seams()
        if refused:
            def stop(*_args, **_kwargs):
                raise daemon_control.ControlError("not this launcher's daemon")
            seams = seams._replace(stop=stop)
            with pytest.raises(PermissionError), runtime_host.released(8770, tmp_path, tmp_path, "a" * 40, seams=seams):
                swapped(tmp_path, target)
            assert host.poll() is None and stopped.unit.started == 0
        else:
            with runtime_host.released(8770, tmp_path, tmp_path, "a" * 40, seams=seams):
                swapped(tmp_path, target)
            assert target.read_bytes() == b"MZ new" and stopped.unit.started == 1
            assert stopped.asked == ["guard", "stop"], "what brings the host back if this process is killed is there before the stop"


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to rename a file a process holds open")
@pytest.mark.parametrize("also_the_host", [False, True])
def test_a_host_is_not_stopped_when_another_launcher_is_held(tmp_path, monkeypatch, also_the_host):
    runtime.protect(tmp_path)
    monkeypatch.setattr(daemon_control, "owns", lambda _root, _port, _running: True)
    held = ["poolhouse-mcp.exe", *([runtime_host.HOST_LAUNCHER] if also_the_host else [])]
    monkeypatch.setattr(runtime_launchers, "held", lambda _directory: sorted(held))
    stopped = Stopped()
    stopped.back = True
    with runtime_host.released(8770, tmp_path, tmp_path, "a" * 40, seams=stopped.seams()):
        pass
    assert stopped.asked == [] and stopped.unit.started == 0


def test_a_host_whose_swap_was_killed_is_started_once_the_old_one_has_left(tmp_path):
    stopped = Stopped()
    leaving = [{"launcher_control": "a" * 32}] * 2
    seams = stopped.seams()._replace(health=lambda port: leaving.pop() if leaving else stopped.health(port))
    assert runtime_host.revive(8770, tmp_path, tmp_path / "bin", "a" * 32, seams=seams)
    assert not leaving and stopped.unit.started == 1 and stopped.spawned == []


def test_a_unit_that_does_not_bring_the_host_up_leaves_it_to_a_direct_start(tmp_path):
    stopped = Stopped(unit_starts=False)
    stopped.unit.start = lambda: False
    assert runtime_host.revive(8770, tmp_path, tmp_path / "bin", "a" * 32, seams=stopped.seams())
    assert stopped.spawned == ["poolhouse.cli.daemon"]


def test_the_guard_leaves_a_host_a_person_ended_or_disabled_stopped(tmp_path):
    stopped = Stopped()
    stopped.unit.ended = True
    assert not runtime_host.revive(8770, tmp_path, tmp_path / "bin", "a" * 32, seams=stopped.seams())
    assert stopped.unit.started == 0 and stopped.spawned == []
