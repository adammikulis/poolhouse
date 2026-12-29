"""A node nobody built is built the first time one is needed, one that no longer starts is built again, and a node that cannot be had is one plain
line, never a traceback."""

from __future__ import annotations

import contextlib
import os
import runpy
import shutil
import sys
from pathlib import Path

import pytest

from poolhouse import (
    device_setup,
    errors,
    jobs,
    lock,
    node_binary,
    node_join_check,
    node_launch,
    node_supervise,
    pool_cli,
    provision,
    runtime,
)
from poolhouse.fleet import daemon, launch
from tests.kit.ports import free_port


@pytest.fixture
def bare(tmp_path, monkeypatch):
    """A state directory with no node chosen, no runtime selected, cargo on the path and installing at need allowed; `node_binary.build` is a
    recorder that writes a node file (each build is different, so a rebuilt node has another checksum)."""
    state = tmp_path / "node"
    state.mkdir()
    monkeypatch.setenv(provision.SWITCH, "on")
    monkeypatch.setattr(runtime, "selection_prefix", lambda: None)
    monkeypatch.setattr(shutil, "which", lambda name, **_: f"/bin/{name}")
    built = tmp_path / "target" / "poolhouse-node"
    built.parent.mkdir()
    made: list[Path] = []

    def build(source, **_):
        made.append(source)
        built.write_bytes(f"a node, build {len(made)}".encode())
        return built
    monkeypatch.setattr(node_binary, "build", build)
    return state, built, made


def test_the_first_start_builds_the_node_from_this_checkout_and_chooses_it(bare):
    state, built, made = bare
    node_launch.provide(state)
    assert node_supervise.pointer(state) == {"binary": str(built), "sha256": node_binary.sha256(built), "built": True}
    assert len(made) == 1 and (made[0] / "app" / "poolhouse-node" / "Cargo.toml").is_file()
    node_launch.provide(state)
    assert len(made) == 1, "asked again, it builds nothing: one device, one build"


@pytest.mark.parametrize("damage", ["gone", "changed"])
def test_a_built_node_that_is_gone_or_no_longer_matches_is_built_again_and_chosen_again(bare, damage):
    state, built, made = bare
    node_launch.provide(state)
    before = node_supervise.pointer(state)
    if damage == "gone":
        built.unlink()
    else:
        built.write_bytes(b"cargo clean and a rebuild by somebody else")
    node_launch.provide(state)
    after = node_supervise.pointer(state)
    assert len(made) == 2 and after["sha256"] == node_binary.sha256(built) and after["sha256"] != before["sha256"] and after["built"] is True
    assert node_supervise.resolve(state) == (built, after["sha256"]), "the node starts again"


def test_a_pin_that_is_gone_is_built_over_and_the_join_check_repairs_it(bare):
    state, built, made = bare
    built.write_bytes(b"an old node somebody pinned")
    node_supervise.point(state, built, node_binary.sha256(built))
    built.unlink()
    step = node_join_check.step_binary(node_join_check.Check(state=state, port=1, beacon_port=2, wait_s=0, binary=None))
    assert step.ok and len(made) == 1
    assert node_supervise.resolve(state) == (built, node_binary.sha256(built))


def test_the_join_check_chooses_again_the_node_it_is_given_over_a_pointer_that_no_longer_matches(bare):
    state, built, made = bare
    built.write_bytes(b"pinned")
    node_supervise.point(state, built, node_binary.sha256(built))
    built.write_bytes(b"rebuilt")
    step = node_join_check.step_binary(node_join_check.Check(state=state, port=1, beacon_port=2, wait_s=0, binary=built))
    assert step.ok and made == [] and node_supervise.resolve(state) == (built, node_binary.sha256(built))


def installed_runtime(tmp_path: Path) -> Path:
    prefix = tmp_path / "runtime"
    source = tmp_path / "runtime-node"
    source.write_bytes(b"a runtime's node")
    node_binary.install(prefix, source)
    return prefix


def test_a_node_that_somebody_chose_or_a_runtime_installed_is_never_built_over(bare, tmp_path, monkeypatch):
    state, built, made = bare
    built.write_bytes(b"chosen")
    node_supervise.point(state, built, node_binary.sha256(built))
    node_launch.provide(state)
    node_supervise.point(state, None)
    prefix = installed_runtime(tmp_path)
    monkeypatch.setattr(runtime, "selection_prefix", lambda: prefix)
    node_launch.provide(state)
    assert made == []
    node_binary.location(prefix).write_bytes(b"tampered")
    with pytest.raises(node_binary.NodeBinaryError, match="checksum"):
        node_launch.provide(state)
    assert made == [], "a runtime whose node is refused is not built over either"


def test_a_runtime_selected_after_the_first_build_replaces_it_and_a_pin_does_not_give_way(bare, tmp_path, monkeypatch):
    state, built, _ = bare
    node_launch.provide(state)
    prefix = installed_runtime(tmp_path)
    assert node_supervise.resolve(state)[0] == built
    monkeypatch.setattr(runtime, "selection_prefix", lambda: prefix)
    assert node_supervise.resolve(state)[0] == node_binary.location(prefix), "the selected runtime wins over the node built here for want of one"
    pinned = tmp_path / "pinned-node"
    pinned.write_bytes(b"pinned")
    node_supervise.point(state, pinned, node_binary.sha256(pinned))
    assert node_supervise.resolve(state)[0] == pinned, "what somebody chose outranks a runtime, as it always did"


@pytest.mark.parametrize("held, says", [
    ("switch", "switched off"),
    ("cargo", "needs Rust"),
    ("source", "no source"),
])
def test_a_node_that_cannot_be_built_is_one_plain_line_that_never_teaches_cargo(bare, tmp_path, monkeypatch, held, says):
    state, _, made = bare
    if held == "switch":
        monkeypatch.setenv(provision.SWITCH, "off")
    elif held == "cargo":
        monkeypatch.setattr(shutil, "which", lambda name, **_: None)
    else:
        monkeypatch.setattr(node_launch, "SOURCE", tmp_path / "no-source")
    with pytest.raises(node_binary.NodeBinaryError, match="no node binary") as refused:
        node_launch.provide(state)
    said = str(refused.value)
    assert says in said and "\n" not in said and "cargo build" not in said
    assert made == [] and node_supervise.pointer(state) == {}


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX stand-in program; the Windows service keeps the account's PATH")
def test_a_service_with_a_bare_path_still_builds_with_the_rust_the_account_has(tmp_path, monkeypatch):
    """launchd starts a login service with no `~/.cargo/bin` on PATH: the self-update's build failed with no such file, for days."""
    home = tmp_path / "cargo-home"
    (home / "bin").mkdir(parents=True)
    program = home / "bin" / "cargo"
    program.write_text('#!/bin/sh\nmkdir -p "$CARGO_TARGET_DIR/release"\necho "$PATH" > "$CARGO_TARGET_DIR/release/poolhouse-node"\n', encoding="utf-8")
    program.chmod(0o700)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("CARGO_HOME", str(home))
    source = tmp_path / "source"
    (source / "app" / "poolhouse-node").mkdir(parents=True)
    (source / "app" / "poolhouse-node" / "Cargo.toml").write_text("", encoding="utf-8")
    made = node_binary.build(source, cache=tmp_path / "cache")
    assert made.read_text(encoding="utf-8").startswith(f"{home / 'bin'}:"), "cargo finds rustc beside it"


class Stop(Exception):
    """What the stand-in supervisor start raises, so a test of `ensure_node` ends where the node would start."""


def refuse_to_start(monkeypatch):
    monkeypatch.setattr(node_launch, "node_health", lambda s: None)
    monkeypatch.setattr(node_launch, "supervised", lambda s: False)

    def start(s, extra):
        raise Stop
    monkeypatch.setattr(node_launch, "_start_supervisor", start)


def test_a_node_that_starts_builds_nothing_and_a_patched_resolve_is_all_ensure_node_asks(bare, monkeypatch):
    state, _, made = bare
    refuse_to_start(monkeypatch)
    monkeypatch.setattr(node_supervise, "resolve", lambda s: (Path("node"), "sum"))
    with pytest.raises(Stop):
        node_launch.ensure_node(state, extra=[])
    assert made == []


def test_ensure_node_builds_before_it_starts_a_supervisor_when_nothing_starts(bare, monkeypatch):
    state, built, made = bare
    refuse_to_start(monkeypatch)
    with pytest.raises(Stop):
        node_launch.ensure_node(state, extra=[])
    assert len(made) == 1 and node_supervise.pointer(state)["binary"] == str(built)


def test_a_missing_node_is_an_error_the_commands_print_not_a_traceback(monkeypatch, capsys):
    missing = node_binary.NodeBinaryError("there is no node binary to start: none is built here")
    assert isinstance(missing, errors.NotRunning)

    def refuse(state, **_):
        raise missing
    monkeypatch.setattr(node_launch, "ensure_node", refuse)
    assert pool_cli.main(["join", "--host", "192.0.2.1", "a-code"]) == 1
    assert "no node binary" in capsys.readouterr().out


def test_the_join_check_builds_what_device_setup_leaves_to_it(tmp_path, bare):
    wanting = device_setup.Needs("windows", "mirrored", False, False, device_setup.Source("build"))
    assert device_setup.binary_of(wanting, tmp_path) is None
    state, built, made = bare
    step = node_join_check.step_binary(node_join_check.Check(state=state, port=1, beacon_port=2, wait_s=0, binary=None))
    assert step.ok and len(made) == 1 and node_supervise.pointer(state)["binary"] == str(built)


def test_a_bundle_starts_the_node_it_carries_and_takes_the_next_ones_after_an_upgrade(bare, tmp_path, monkeypatch):
    state, _, made = bare
    carried = tmp_path / "unpacked" / "node" / node_binary.name()
    carried.parent.mkdir(parents=True)
    carried.write_bytes(b"the node of this bundle")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "unpacked"), raising=False)
    node_launch.provide(state)
    kept = state / "shipped" / node_binary.name()
    assert node_supervise.resolve(state) == (kept, node_binary.sha256(carried)) and os.access(kept, os.X_OK)
    carried.write_bytes(b"the node of the next bundle")
    node_launch.provide(state)
    assert node_supervise.resolve(state) == (kept, node_binary.sha256(carried)) and kept.read_bytes() == b"the node of the next bundle"
    chosen = tmp_path / "chosen-node"
    chosen.write_bytes(b"a node somebody chose")
    node_supervise.point(state, chosen, node_binary.sha256(chosen))
    node_launch.provide(state)
    assert node_supervise.resolve(state) == (chosen, node_binary.sha256(chosen)) and made == []


def test_a_bundle_keeps_its_tailscale_library_where_the_node_loads_it_before_the_node_starts(bare, tmp_path, monkeypatch):
    state, _, _ = bare
    name = {"win32": "poolhousetail.dll", "darwin": "libpoolhousetail.dylib"}.get(sys.platform, "libpoolhousetail.so")
    unpacked = tmp_path / "unpacked"
    (unpacked / "node").mkdir(parents=True)
    (unpacked / "tailnet").mkdir()
    (unpacked / "node" / node_binary.name()).write_bytes(b"the node of this bundle")
    (unpacked / "tailnet" / name).write_bytes(b"the library of this bundle")
    (unpacked / "tailnet" / "NOTICES.txt").write_text("notices", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(unpacked), raising=False)
    node_launch.provide(state)
    assert (state / "tailnet" / name).read_bytes() == b"the library of this bundle"
    assert (state / "tailnet" / "NOTICES.txt").is_file()

    @contextlib.contextmanager
    def held(path):
        raise PermissionError("a running node has this library loaded")
        yield path

    (unpacked / "tailnet" / name).write_bytes(b"the library of the next bundle")
    monkeypatch.setattr(node_binary, "writing", held)
    node_launch.provide(state)
    assert (state / "tailnet" / name).read_bytes() == b"the library of this bundle", "the loaded one stays until the next start"


@pytest.mark.parametrize("carries", [True, False])
def test_a_bundles_daemon_starts_its_node_before_its_services(carries, tmp_path, monkeypatch):
    order = []

    class Runtime:
        def __init__(self, options):
            self.root, self.files_root = tmp_path, tmp_path

        def __getattr__(self, name):
            return lambda: order.append(name)

    monkeypatch.setattr(daemon, "DaemonRuntime", Runtime)
    monkeypatch.setattr(daemon, "name_process", lambda _name: None)
    monkeypatch.setattr(node_binary, "shipped", lambda: tmp_path / "node" if carries else None)
    monkeypatch.setattr(node_launch, "ensure_node", lambda: order.append("node"))
    daemon.serve(daemon.DaemonOptions(start_node=node_launch.start_carried))
    assert order[:4] == (["configure", "node", "services", "initialize_listener"] if carries else ["configure", "services", "initialize_listener", "updates"])


def test_a_bundle_with_no_prepared_runtime_runs_its_own_node_supervisor_and_no_other_module(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(runtime, "available", lambda: None)
    assert jobs.module_command("poolhouse.node_launch", ["supervise"]) == [sys.executable, "-m", "poolhouse.node_launch", "supervise"]
    with pytest.raises(OSError, match="standalone runtime"):
        jobs.module_command("poolhouse.fleet.train_shard", [])


def test_the_bundles_own_node_supervisor_unpacks_its_own_copy(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(runtime, "available", lambda: None)
    for name in ("_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_MEIPASS2"):
        monkeypatch.setenv(name, str(tmp_path / "unpacked"))
    monkeypatch.setattr(jobs, "_start", lambda _command, environment, _out, _disclaimed: started.append(environment) or (1, None))
    jobs.detach("poolhouse.node_launch", ["supervise"], log=tmp_path / "supervisor.log")
    (environment,) = started
    assert environment.get("PYINSTALLER_RESET_ENVIRONMENT") == "1", "a onefile child of its own executable shares the daemon's unpacked files"
    assert not [name for name in environment if name.startswith(("_PYI_", "_MEIPASS"))]


def test_a_node_start_that_waits_too_long_for_another_does_not_end_the_daemon(tmp_path, monkeypatch):
    def busy():
        raise lock.Busy("another process holds node-build.lock")
    monkeypatch.setattr(node_binary, "shipped", lambda: tmp_path / "node")
    monkeypatch.setattr(node_launch, "ensure_node", busy)
    assert node_launch.start_carried() == "another process holds node-build.lock"


def test_the_bundles_entry_point_hands_its_daemon_the_node_start_and_the_pool_actions(monkeypatch):
    got = []

    def run(_arguments, *, handed):
        got.append(handed)
        return 0

    monkeypatch.setattr(launch, "already_running", lambda _port: None)
    monkeypatch.setattr(launch, "_open_when_ready", lambda *_args: None)
    monkeypatch.setattr(launch.windows_firewall, "check", lambda: True)
    monkeypatch.setattr(daemon, "run", run)
    monkeypatch.setattr(sys, "argv", ["poolhouse-headless", "--no-browser", "--port", str(free_port())])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(Path(__file__).parents[1] / "packaging/launcher-headless.py"), run_name="__main__")
    assert stopped.value.code == 0
    (handed,) = got
    assert handed.start_node is node_launch.start_carried
    assert handed.pool_actions is not None and handed.keepers
