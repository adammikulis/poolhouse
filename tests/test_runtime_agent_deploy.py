"""`ensure`, `rollback` and `restart-host` are attributed and audited, never refused for lack of a person, a lead agent or a session.

Each test runs the real `poolhouse runtime` command in-process against a temporary git checkout and a temporary runtimes root, with
no board and no node; only the wheel build is replaced by the deploy tests' fake builder, and the activity log (silent under test)
by a list that keeps what the command asked it to record. `pin` and `unpin` keep the `runtime.deploy` gate.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_runtime_deploy import builder, commit, world  # noqa: F401

from poolhouse import authority, runtime_cli, runtime_deploy, runtime_store, runtime_trust
from poolhouse.activity import writer
from poolhouse.board.session import AGENT_ENV

pytestmark = pytest.mark.slow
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


def deploys():
    return [row for row in RECORDS if row.kind == "runtime.deploy"]


def selected():
    return runtime_store.selection().get("commit", "")


def test_an_agent_s_ensure_deploys_and_is_audited_with_the_agent_and_asks_no_authority(lead, monkeypatch, capsys):
    repo, _, _ = lead
    monkeypatch.setenv(AGENT_ENV, "runtime-agent")
    head = commit(repo, "a")
    assert runtime_cli.main(["ensure"]) == 0, capsys.readouterr().out
    assert selected() == head
    [entry] = deploys()
    assert (entry.outcome, entry.meta["command"], entry.meta["agent"]) == ("switched", "ensure", "runtime-agent")
    assert entry.meta["person"] is False and entry.meta["caller"] == "agent"
    assert not [row for row in authority.audit_rows() if row["event"] == "authority.use"]


def test_an_agent_with_no_session_deploys_and_is_audited_without_a_name(lead, monkeypatch):
    repo, _, _ = lead
    monkeypatch.delenv(AGENT_ENV, raising=False)
    head = commit(repo, "a")
    assert runtime_cli.main(["ensure"]) == 0 and selected() == head
    [entry] = deploys()
    assert (entry.outcome, entry.meta["agent"], entry.meta["caller"], entry.actor) == ("switched", "", "agent", None)


def test_the_gate_being_the_person_s_refuses_nothing_and_the_selection_moves(lead):
    repo, _, _ = lead
    commit(repo, "a")
    authority.set_state(["ALL"], authority.PERSON, by="lead")
    head = commit(repo, "b")
    assert runtime_cli.main(["ensure"]) == 0 and selected() == head
    assert [entry.outcome for entry in deploys()] == ["switched"]


def test_rollback_needs_no_agent_and_asks_no_authority(lead, monkeypatch):
    repo, _, _ = lead
    monkeypatch.delenv(AGENT_ENV, raising=False)
    first = commit(repo, "a")
    runtime_cli.main(["ensure"])
    commit(repo, "b")
    runtime_cli.main(["ensure"])
    authority.set_state(["ALL"], authority.PERSON, by="lead")
    assert runtime_cli.main(["rollback"]) == 0 and selected() == first
    assert [e.meta["command"] for e in deploys()].count("rollback") == 1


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
    assert "for a person" in capsys.readouterr().err
    assert deploys()[-1].outcome == "refused" and deploys()[-1].meta["command"] == "pin"
    assert not runtime_store.read_state().get("pinned")
