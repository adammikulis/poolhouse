"""`ensure` of a published tip and `restart-host` are attributed and audited, never refused for lack of a person, a lead agent or a session.
A `rollback` by a process an agent started needs the node to authenticate that agent (revived from its native session id first); a
person's, or any process no agent started, needs none.

Each test runs the real `poolhouse runtime` command in-process against a temporary git checkout and a temporary runtimes root, with
no board and no node unless it names one; only the wheel build is replaced by the deploy tests' fake builder, and the activity log
(silent under test) by a list that keeps what the command asked it to record. `pin` and `unpin` keep the `runtime.deploy` gate.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from test_runtime_deploy import agent, board_world, builder, commit, world  # noqa: F401

from poolhouse import (
    authority,
    jobs,
    node_launch,
    runtime_cli,
    runtime_deploy,
    runtime_store,
    runtime_trust,
)
from poolhouse.activity import writer
from poolhouse.board import credentials
from poolhouse.board.session import AGENT_ENV
from poolhouse.serve import broker_wire

pytestmark = pytest.mark.slow
pytest_plugins = ["node_kit"]
RECORDS: list[SimpleNamespace] = []


@pytest.fixture
def lead(world, monkeypatch):  # noqa: F811
    """The deploy world as an agent-started process: marked, naming the recorded checkout, building with the fake builder."""
    repo, launchers, _ = world
    monkeypatch.setenv("CLAUDECODE", "1")
    # the scrub of POOLHOUSE_HOME has its own tests (test_runtime_trust); here the state root must stay the temporary one
    monkeypatch.setattr(runtime_trust, "ignore_redirects", lambda: [])
    monkeypatch.delenv("POOLHOUSE_AUTHORITY_FLOOR", raising=False)
    runtime_deploy.prepare_root()
    runtime_store.write_state({"checkout": str(repo), "launchers": str(launchers)})
    RECORDS.clear()
    monkeypatch.setattr(writer, "record", lambda kind, **said: RECORDS.append(SimpleNamespace(kind=kind, **said)) or True)
    monkeypatch.setattr(runtime_cli.node_launch, "swap", lambda **kw: {"action": "idle", "detail": "no node runs in this test"})
    fake = {"build": builder()}
    real = runtime_deploy.ensure
    monkeypatch.setattr(runtime_deploy, "ensure", lambda plan, **kw: real(plan, builder=fake["build"], **kw))
    return repo, launchers, fake


@pytest.fixture
def board_lead(board_world, agent, workspace_node, lead, monkeypatch):  # noqa: F811
    """`lead` on a board whose agent the node knows: a marked process that names its session in the environment alone.

    The board (and with it the state root the node's folder gives) comes first: `lead` records the source checkout under it."""
    monkeypatch.setattr(node_launch, "default_state", lambda: workspace_node.state)
    return lead


def deploys():
    return [row for row in RECORDS if row.kind == "runtime.deploy"]


def selected():
    return runtime_store.selection().get("commit", "")


def test_an_agent_s_ensure_deploys_and_is_audited_as_an_agent_whose_name_no_session_vouches_for_and_asks_no_authority(lead, monkeypatch, capsys):
    repo, _, _ = lead
    monkeypatch.setenv(AGENT_ENV, "runtime-agent")
    head = commit(repo, "a")
    assert runtime_cli.main(["ensure"]) == 0, capsys.readouterr().out
    assert selected() == head
    [entry] = deploys()
    assert (entry.outcome, entry.meta["command"]) == ("switched", "ensure")
    assert entry.meta["person"] is False and entry.meta["caller"] == "agent"
    assert (entry.actor, entry.meta["agent"]) == ("agent:unavailable", ""), "a name the process claims is a label, never the actor"
    assert not [row for row in authority.audit_rows() if row["event"] == "authority.use"]


def test_an_agent_with_no_session_deploys_and_is_audited_without_a_name(lead, monkeypatch):
    repo, _, _ = lead
    monkeypatch.delenv(AGENT_ENV, raising=False)
    head = commit(repo, "a")
    assert runtime_cli.main(["ensure"]) == 0 and selected() == head
    [entry] = deploys()
    assert (entry.outcome, entry.meta["agent"], entry.meta["caller"], entry.actor) == ("switched", "", "agent", "agent:unavailable")


def test_the_gate_being_the_person_s_refuses_nothing_and_the_selection_moves(lead):
    repo, _, _ = lead
    commit(repo, "a")
    authority.set_state(["ALL"], authority.PERSON, by="lead")
    head = commit(repo, "b")
    assert runtime_cli.main(["ensure"]) == 0 and selected() == head
    assert [entry.outcome for entry in deploys()] == ["switched"]


def test_a_person_rolls_back_without_an_agent_and_asks_no_authority(lead, monkeypatch):
    repo, _, _ = lead
    monkeypatch.delenv(AGENT_ENV, raising=False)
    first = commit(repo, "a")
    runtime_cli.main(["ensure"])
    commit(repo, "b")
    runtime_cli.main(["ensure"])
    second = selected()
    authority.set_state(["ALL"], authority.PERSON, by="lead")
    monkeypatch.delenv("CLAUDECODE")  # nothing marks this process as an agent's
    assert runtime_cli.main(["rollback"]) == 0 and selected() == first != second
    assert [e.meta["command"] for e in deploys()].count("rollback") == 1


def test_an_agent_started_process_that_cannot_be_authenticated_cannot_roll_back(lead, monkeypatch):
    repo, _, _ = lead
    monkeypatch.delenv(AGENT_ENV, raising=False)
    commit(repo, "a")
    runtime_cli.main(["ensure"])
    commit(repo, "b")
    runtime_cli.main(["ensure"])
    now = selected()
    assert runtime_cli.main(["rollback"]) == 1
    assert selected() == now and deploys()[-1].outcome == "refused"


def two_builds(repo):
    """Deploy two commits, one after the other; the first one's commit."""
    first = commit(repo, "a")
    assert runtime_cli.main(["ensure", "--no-update"]) == 0
    commit(repo, "b")
    assert runtime_cli.main(["ensure", "--no-update"]) == 0
    return first


def test_an_authenticated_lead_rolls_back_and_is_audited_by_name(board_lead, agent):  # noqa: F811
    repo, _, _ = board_lead
    first = two_builds(repo)
    assert runtime_cli.main(["rollback"]) == 0 and selected() == first
    last = deploys()[-1]
    assert (last.meta["command"], last.outcome, last.actor, last.meta["agent"]) == ("rollback", "switched", f"agent:{agent.name}", agent.name)


def test_a_lead_whose_token_is_gone_is_revived_from_its_native_session_id_and_rolls_back(board_lead, agent, workspace_node, monkeypatch):  # noqa: F811
    repo, _, _ = board_lead
    first = two_builds(repo)
    credentials.forget(workspace_node.state, workspace_node.board, agent.name)
    monkeypatch.setenv("POOLHOUSE_SESSION_ID", agent.session)
    monkeypatch.setenv("POOLHOUSE_SESSION_HARNESS", "claude-code")
    assert runtime_cli.main(["rollback"]) == 0 and selected() == first
    assert deploys()[-1].actor == f"agent:{agent.name}"


def test_a_lead_the_node_does_not_know_and_names_no_native_session_cannot_roll_back(board_lead, agent, workspace_node):  # noqa: F811
    repo, _, _ = board_lead
    two_builds(repo)
    now = selected()
    credentials.forget(workspace_node.state, workspace_node.board, agent.name)
    assert runtime_cli.main(["rollback"]) == 1
    assert selected() == now and deploys()[-1].outcome == "refused"


def test_a_process_that_only_names_a_subagent_cannot_roll_back(lead, monkeypatch):
    repo, _, _ = lead
    monkeypatch.delenv(AGENT_ENV, raising=False)
    two_builds(repo)
    now = selected()
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setenv(authority.SUBAGENT_ENV, "helper")
    assert runtime_cli.main(["rollback"]) == 1
    assert selected() == now and deploys()[-1].outcome == "refused"


def test_a_failed_smoke_under_an_agent_s_deploy_leaves_the_selection_alone(lead):
    repo, _, fake = lead
    launchers = runtime_cli._launchers("")
    first = commit(repo, "a")
    runtime_cli.main(["ensure"])
    before = (launchers / "poolhouse-workspace").read_bytes()
    commit(repo, "b")
    fake["build"] = builder(hook_code=3)
    assert runtime_cli.main(["ensure"]) == 1
    assert selected() == first and (launchers / "poolhouse-workspace").read_bytes() == before
    assert deploys()[-1].outcome == "failed"


def test_a_process_no_agent_started_is_audited_as_unattended(lead, monkeypatch):
    repo, _, _ = lead
    head = commit(repo, "a")
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.delenv(AGENT_ENV, raising=False)
    assert runtime_cli.main(["ensure"]) == 0 and selected() == head
    assert deploys()[-1].meta["caller"] == "unattended" and deploys()[-1].meta["person"] is False


def the_background_start(monkeypatch):
    """What `ensure --background` asks `jobs.detach` to start, and the environment it would start it in; nothing is started."""
    asked = {}

    def detach(module, argv, **_named):
        asked.update(module=module, argv=list(argv), env=dict(os.environ))
        return SimpleNamespace(pid=0)

    monkeypatch.setattr(jobs, "detach", detach)
    return asked


def test_a_lead_with_no_session_refreshes_to_a_published_commit_in_the_background_as_the_system(lead, monkeypatch, capsys):
    repo, _, _ = lead
    first = commit(repo, "a")
    assert runtime_cli.main(["ensure"]) == 0 and selected() == first
    head = commit(repo, "b")
    for name in (AGENT_ENV, "POOLHOUSE_BOARD"):
        monkeypatch.delenv(name, raising=False)
    asked = the_background_start(monkeypatch)
    assert runtime_cli.main(["ensure", "--background"]) == 0, capsys.readouterr().err
    assert asked["module"] == "poolhouse.runtime_cli" and not set(runtime_cli.IDENTITY) & asked["env"].keys(), "the build carries no agent"
    assert os.environ["CLAUDECODE"] == "1", "and the command that started it keeps its own environment"
    assert "--agent" not in asked["argv"] and selected() == first
    for name in runtime_cli.IDENTITY:
        monkeypatch.delenv(name, raising=False)
    RECORDS.clear()
    assert runtime_cli.main(asked["argv"]) == 0 and selected() == head
    [entry] = deploys()
    assert (entry.actor, entry.outcome, entry.meta["agent"]) == ("system:runtime", "switched", "")


def test_a_background_refresh_needs_no_delegation_and_a_subagent_starts_none(lead, monkeypatch, capsys):
    repo, _, _ = lead
    commit(repo, "a")
    asked = the_background_start(monkeypatch)
    authority.set_state(["runtime.deploy"], authority.PERSON, by="lead")
    monkeypatch.setenv(authority.SUBAGENT_ENV, "helper")
    assert runtime_cli.main(["ensure", "--background"]) == 1 and "subagent" in capsys.readouterr().err and not asked
    monkeypatch.delenv(authority.SUBAGENT_ENV)
    assert runtime_cli.main(["ensure", "--background"]) == 0 and asked["argv"][0] == "ensure", "the gate is the person's and the refresh goes on"


def test_dev_delegates_the_deploy_gate_and_prod_keeps_it_with_the_person(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("POOLHOUSE_AUTHORITY_FLOOR", raising=False)
    assert authority.GATES["runtime.deploy"] == "runtime"
    assert "runtime.deploy" not in authority.PROD_DELEGATED
    assert authority.state_of("runtime.deploy") == authority.DELEGATED


def test_restart_host_asks_no_authority_and_is_audited(lead, capsys, monkeypatch):
    repo, _, _ = lead
    commit(repo, "a")
    runtime_cli.main(["ensure"])
    authority.set_state(["ALL"], authority.PERSON, by="lead")
    monkeypatch.setattr(runtime_cli.runtime_host, "restart", lambda port, root, **kw: runtime_deploy.Outcome("not-running", "a" * 40, "nothing answers"))
    assert runtime_cli.main(["restart-host", "--port", "8770"]) == 0
    assert "not-running" in capsys.readouterr().out
    last = deploys()[-1]
    assert (last.outcome, last.meta["command"], last.meta["caller"]) == ("not-running", "restart-host", "agent")


def test_pin_and_unpin_keep_the_gate_for_an_agent_started_process(lead, capsys):
    authority.set_state(["runtime.deploy"], authority.PERSON, by="lead")
    assert runtime_cli.main(["pin"]) == 1
    assert "the gate runtime.deploy is held back from agents" in capsys.readouterr().err
    assert deploys()[-1].outcome == "refused" and deploys()[-1].meta["command"] == "pin"
    assert not runtime_store.read_state().get("pinned")


@pytest.mark.parametrize("again", [["ensure", "--no-update"], ["ensure", "--background"]])
def test_an_ensure_that_changes_nothing_still_asks_the_broker_to_hand_over(lead, monkeypatch, capsys, again):
    repo, _, _ = lead
    commit(repo, "a")
    assert runtime_cli.main(["ensure", "--no-update"]) == 0
    monkeypatch.setattr(broker_wire, "replace_stale", lambda: "busy")
    capsys.readouterr()
    assert runtime_cli.main(again) == 0
    assert "broker runs older code" in capsys.readouterr().out
