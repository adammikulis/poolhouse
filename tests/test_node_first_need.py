"""A node nobody built is built the first time one is needed, and a node that cannot be had is one plain line, never a traceback."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from poolhouse import (
    device_setup,
    errors,
    node_binary,
    node_join_check,
    node_launch,
    node_supervise,
    pool_cli,
    provision,
    runtime,
)
from poolhouse.board import client as board_client


@pytest.fixture
def bare(tmp_path, monkeypatch):
    """A state directory with no node chosen, no runtime selected, cargo on the path and installing at need allowed."""
    state = tmp_path / "node"
    state.mkdir()
    monkeypatch.setenv(provision.SWITCH, "on")
    monkeypatch.setattr(runtime, "selection_prefix", lambda: None)
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")
    built = tmp_path / "built" / "poolhouse-node"
    built.parent.mkdir()
    built.write_bytes(b"a node")
    made: list[Path] = []
    monkeypatch.setattr(node_binary, "build", lambda source, **_: made.append(source) or built)
    return state, built, made


def test_the_first_start_builds_the_node_from_this_checkout_and_chooses_it(bare):
    state, built, made = bare
    node_launch.provide(state)
    assert node_supervise.pointer(state) == {"binary": str(built), "sha256": node_binary.sha256(built)}
    assert len(made) == 1 and (made[0] / "app" / "poolhouse-node" / "Cargo.toml").is_file()
    node_launch.provide(state)
    assert len(made) == 1, "asked again, it builds nothing: one device, one build"


def test_a_node_that_is_chosen_or_installed_is_never_built_over(bare, tmp_path, monkeypatch):
    state, built, made = bare
    node_supervise.point(state, built, node_binary.sha256(built))
    node_launch.provide(state)
    node_supervise.point(state, None)
    monkeypatch.setattr(runtime, "selection_prefix", lambda: tmp_path)
    node_launch.provide(state)
    assert made == []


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
        monkeypatch.setattr(shutil, "which", lambda name: None)
    else:
        monkeypatch.setattr(node_launch, "SOURCE", tmp_path / "no-source")
    with pytest.raises(node_binary.NodeBinaryError, match="no node binary") as refused:
        node_launch.provide(state)
    said = str(refused.value)
    assert says in said and "\n" not in said and "cargo build" not in said
    assert made == [] and node_supervise.pointer(state) == {}


def test_the_node_is_provided_before_anything_asks_which_binary_to_start(bare, monkeypatch):
    state, _, _ = bare
    order: list[str] = []
    monkeypatch.setattr(node_launch, "node_health", lambda s: None)
    monkeypatch.setattr(node_launch, "provide", lambda s: order.append("provide"))

    class Stop(Exception):
        pass

    def resolve(s):
        order.append("resolve")
        raise Stop
    monkeypatch.setattr(node_supervise, "resolve", resolve)
    with pytest.raises(Stop):
        node_launch.ensure_node(state, extra=[])
    assert order == ["provide", "resolve"]


def test_a_missing_node_is_an_error_the_commands_print_not_a_traceback(monkeypatch, capsys):
    missing = node_binary.NodeBinaryError("there is no node binary to start: none is built here")
    assert isinstance(missing, errors.NotRunning)

    def refuse(state, **_):
        raise missing
    monkeypatch.setattr(node_launch, "ensure_node", refuse)
    monkeypatch.setattr(board_client.Client, "_exchange", lambda self, request: refuse(self.state))
    assert pool_cli.main(["join", "--host", "192.0.2.1", "a-code"]) == 1
    assert "no node binary" in capsys.readouterr().out


def test_the_join_check_builds_what_device_setup_leaves_to_it(tmp_path, bare):
    wanting = device_setup.Needs("windows", "mirrored", False, False, device_setup.Source("build"))
    assert device_setup.binary_of(wanting, tmp_path) is None
    state, built, made = bare
    step = node_join_check.step_binary(node_join_check.Check(state=state, port=1, beacon_port=2, wait_s=0, binary=None))
    assert step.ok and len(made) == 1 and node_supervise.pointer(state)["binary"] == str(built)
