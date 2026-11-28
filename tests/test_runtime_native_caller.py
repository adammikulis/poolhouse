"""Runtime operations derive their live native caller without identity exports or a caller cwd."""

import os

import pytest
from test_runtime_unmerged import cli_args, reviewed as _reviewed

from poolhouse import (
    authority,
    caller,
    node_launch,
    runtime_board,
    runtime_cli,
    runtime_deploy,
    runtime_source,
    runtime_unmerged,
)
from poolhouse.activity import writer
from poolhouse.board import credentials

pytest_plugins = ["node_kit"]
reviewed = _reviewed


@pytest.fixture
def native(reviewed, monkeypatch):
    project, node, _, _, _, _ = reviewed
    for name in (*caller.AGENT_MARKERS, authority.AGENT_ENV, authority.SUBAGENT_ENV, "POOLHOUSE_WORKSPACE_TOKEN",
                 "POOLHOUSE_SESSION_ID", "POOLHOUSE_SESSION_HARNESS"):
        monkeypatch.delenv(name, raising=False)
    actor = node.member("runtime-native-root", harness="codex")
    monkeypatch.setenv("CODEX_THREAD_ID", actor.session)
    return project, node, actor, reviewed


def test_native_reviewed_plan_and_board_actor_need_no_exports(native):
    project, _node, actor, original = native
    args = cli_args(original, "--ref", original[4][:12])
    args.review_branch = ""
    plan = runtime_cli.plan_from(args)
    assert not os.environ.get(authority.AGENT_ENV) and not os.environ.get("POOLHOUSE_AGENT")
    assert plan.agent == plan.allow_unmerged.actor == actor.name
    assert plan.commit == plan.allow_unmerged.commit == original[4]
    held = runtime_board.acting(plan.checkout, plan.agent)
    assert held.name == actor.name and held.client.autostart is False
    assert held.board == plan.allow_unmerged.board
    runtime_source.admit(project.root, plan.commit, allow_unmerged=plan.allow_unmerged)


def test_a_lead_whose_token_is_gone_is_revived_from_its_native_session_id_before_a_reviewed_deploy_is_planned(native, monkeypatch):
    project, node, actor, original = native
    credentials.forget(node.state, node.board, actor.name)
    monkeypatch.setattr(node_launch, "default_state", lambda: node.state)
    args = cli_args(original, "--ref", original[4][:12], "--no-update")
    args.review_branch = ""
    planned = []
    monkeypatch.setattr(runtime_cli, "_run", lambda _args, plan: planned.append(plan) or runtime_deploy.Outcome("switched", plan.commit))
    assert runtime_cli._ensure(args) == 0
    [plan] = planned
    assert plan.agent == plan.allow_unmerged.actor == actor.name and plan.allow_unmerged.commit == original[4]


def test_reviewed_native_operation_is_bound_to_primary_even_outside_it(native, monkeypatch, tmp_path):
    project, _, actor, original = native
    monkeypatch.chdir(tmp_path)
    granted = runtime_unmerged.approve(project.root, original[4])
    runtime_unmerged.validate(granted, project.root, original[4])
    assert granted.actor == actor.name


def test_explicit_plan_name_cannot_replace_the_actual_native_actor(native):
    project, node, _, _ = native
    other = node.member("another-root", harness="codex")
    assert runtime_board.acting(project.root, other.name) is None


def test_native_board_actor_is_the_authenticated_caller_named_by_the_plan(native):
    project, _, actor, _ = native
    held = runtime_board.acting(project.root, actor.name)
    assert held is not None and held.name == actor.name
    assert runtime_board.acting(project.root, "") is None, "a plan with no agent posts nothing"


def test_node_loss_after_admission_does_not_start_a_node(native, monkeypatch):
    project, node, actor, _ = native
    current = authority.current_agent

    def stop_after_admission(**options):
        caller = current(**options)
        node.stop()
        return caller

    monkeypatch.setattr(authority, "current_agent", stop_after_admission)
    monkeypatch.setattr(node_launch, "ensure_node", lambda *_a, **_k: pytest.fail("started the daemon"))
    assert runtime_board.acting(project.root, actor.name) is None


@pytest.mark.parametrize("case", ["child", "retired", "unknown"])
def test_unavailable_native_authority_cannot_take_an_existing_review(native, monkeypatch, case):
    project, node, actor, original = native
    if case == "child":
        child = node.member("runtime-native-child", harness="codex", parent=actor)
        monkeypatch.setenv("CODEX_THREAD_ID", child.session)
    elif case == "retired":
        node.session(actor).retire()
    else:
        monkeypatch.setenv("CODEX_THREAD_ID", "unknown-native")
    with pytest.raises(runtime_source.DeployError):
        runtime_unmerged.approve(project.root, original[4])
    assert runtime_board.acting(project.root, actor.name) is None


@pytest.mark.parametrize("gate", ["runtime.deploy", "runtime.deploy-unmerged"])
def test_native_caller_cannot_turn_a_person_gate_into_delegation(native, gate):
    project, _, actor, original = native
    authority.set_state([gate], authority.PERSON, by=actor.name)
    with pytest.raises(runtime_source.DeployError):
        runtime_unmerged.approve(project.root, original[4])


def audited(project, monkeypatch, *, label: str = "", commit: str = "a" * 40):
    """What `runtime_cli._audited` records for a command whose caller names itself `label`, run from the source `project`."""
    rows = []
    args = runtime_cli.GROUP.parser().parse_args(["ensure", "--checkout", str(project.root), *(["--agent", label] if label else [])])
    args._primary = project.root
    monkeypatch.setattr(writer, "record", lambda _kind, **row: not rows.append(row))
    runtime_cli._audited(args, "ensure", commit, "refused")
    return rows


def test_outside_cwd_audit_uses_the_authenticated_source_caller(native, monkeypatch, tmp_path):
    project, _, actor, _ = native
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(writer.ENV_ACTOR, "agent:forged-label")
    rows = audited(project, monkeypatch, label="forged-label")
    assert rows[0]["actor"] == f"agent:{actor.name}"
    assert rows[0]["meta"]["agent"] == actor.name


def test_failed_native_authentication_never_borrows_an_audit_identity(native, monkeypatch):
    project, _, _, _ = native
    monkeypatch.setenv("CODEX_THREAD_ID", "unknown-native")
    monkeypatch.setenv(writer.ENV_ACTOR, "agent:forged-label")
    rows = audited(project, monkeypatch, label="forged-label")
    assert rows[0]["actor"] == "agent:unavailable"
    assert rows[0]["meta"]["agent"] == "" and not rows[0]["meta"]["person"]


def test_readonly_runtime_plan_needs_no_workspace_registration(native, monkeypatch):
    project, _, _, _ = native
    monkeypatch.setenv("CODEX_THREAD_ID", "unknown-native")
    args = runtime_cli.GROUP.parser().parse_args(["status", "--checkout", str(project.root)])
    plan = runtime_cli.plan_from(args, deploying=False)
    assert plan.checkout == project.root and plan.agent == ""


def test_subagent_selector_alone_is_audited_as_an_unavailable_agent(native, monkeypatch):
    project, _, _, original = native
    for name in (*caller.AGENT_MARKERS, authority.AGENT_ENV, "POOLHOUSE_WORKSPACE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(authority.SUBAGENT_ENV, "unknown-child")
    rows = audited(project, monkeypatch, commit=original[4])
    assert rows[0]["actor"] == "agent:unavailable"
    assert not rows[0]["meta"]["person"]


@pytest.mark.parametrize("mode", ["child", "root", "unknown", "conflict", "retired", "offline", "wrong-name"])
def test_automatic_hook_refresh_only_skips_an_authenticated_live_child(native, monkeypatch, mode):
    _project, node, parent, original = native
    child = node.member("refresh-child", harness="codex", parent=parent)
    monkeypatch.setenv("CODEX_THREAD_ID", parent.session if mode == "root" else child.session)
    if mode == "unknown":
        monkeypatch.setenv("CODEX_THREAD_ID", "unknown-child")
    elif mode == "conflict":
        monkeypatch.setenv(authority.AGENT_ENV, parent.name)
    elif mode == "retired":
        node.session(child).retire()
    elif mode == "offline":
        node.stop()
        monkeypatch.setattr(node_launch, "ensure_node", lambda *_args, **_kwargs: pytest.fail("started node"))
    args = cli_args(original)
    args.hook_refresh = True
    args.background = True
    args.allow_unmerged = False
    if mode == "wrong-name":
        args.agent = parent.name
    monkeypatch.setattr(runtime_cli, "_planned", lambda _args: pytest.fail("normal refresh path"))
    if mode == "child":
        assert runtime_cli._ensure(args) == 0
    else:
        with pytest.raises(pytest.fail.Exception, match="normal refresh path"):
            runtime_cli._ensure(args)


def test_explicit_child_refresh_still_refuses_deployment(native, monkeypatch):
    _, node, parent, original = native
    child = node.member("explicit-refresh-child", harness="codex", parent=parent)
    monkeypatch.setenv("CODEX_THREAD_ID", child.session)
    args = cli_args(original)
    args.background = True
    args.allow_unmerged = False
    with pytest.raises(runtime_source.DeployError, match="a subagent starts no runtime deploy"):
        runtime_cli._ensure(args)
