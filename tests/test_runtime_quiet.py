"""A runtime deploy writes no board row: it never touches the board, whatever its outcome, so a board that is present holds
the same rows before and after."""

from __future__ import annotations

import pytest
from test_runtime_deploy import agent, board_world, builder, commit, plan_for, world  # noqa: F401

from poolhouse import runtime_deploy, runtime_git

pytestmark = pytest.mark.slow
pytest_plugins = ["node_kit"]
KINDS = ("message", "lease", "audit", "identity", "landing", "note")


def rows(me) -> dict[str, int]:
    """How many rows of each kind the board holds, read through the node."""
    return {kind: len(me.read_all(kind=kind)) for kind in KINDS}


def test_an_ensure_with_nothing_to_do_writes_no_row(board_world, workspace_node, agent):  # noqa: F811
    repo, launchers, _ = board_world
    commit(repo, "a")
    me = workspace_node.session(agent)
    assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder()).action == "switched"
    before = rows(me)
    for _ in range(3):
        assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder()).action == "current"
    assert rows(me) == before


def test_a_cutover_that_finds_the_boundary_held_writes_no_row_and_the_next_one_switches(board_world, workspace_node, agent):  # noqa: F811
    repo, launchers, _ = board_world
    commit(repo, "a")
    me = workspace_node.session(agent)
    runtime_deploy.ensure(plan_for(repo, launchers), builder=builder())
    commit(repo, "b")
    before = rows(me)
    with runtime_git.crossing(repo, note="a landing"):
        for _ in range(3):
            assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder()).action == "busy"
    assert rows(me) == before
    assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder()).action == "switched"
    assert rows(me) == before


def test_a_build_that_fails_its_smoke_writes_no_row(board_world, workspace_node, agent):  # noqa: F811
    repo, launchers, _ = board_world
    commit(repo, "a")
    me = workspace_node.session(agent)
    runtime_deploy.ensure(plan_for(repo, launchers), builder=builder())
    commit(repo, "b")
    before = rows(me)
    assert runtime_deploy.ensure(plan_for(repo, launchers), builder=builder(hook_code=3)).action == "failed"
    assert rows(me) == before
