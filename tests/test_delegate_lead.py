"""An agent whose lead has ended: it is its own lead and never waits, the owner's message still reaches it, and the next main session of the
board takes it over.

PLUMBING ONLY: the node, its board, the sessions and the records on disk (the test's own state root) are real; no model and no harness ran.
"""

from __future__ import annotations

import os
import threading
import time

from poolhouse import (
    agent_task_lead,
    agent_task_passes,
    agent_task_record,
    agent_task_steer,
    agent_task_store as store,
    agent_tasks,
    jobs,
    lead_bridge,
)
from poolhouse.workspace import board_cli

pytest_plugins = ["node_kit", "agent_task_kit"]

NAME = "claude-0a0a0a"


def orphaned(node, lead, state="working"):
    """A run on the board whose lead has then ended."""
    child = node.member(NAME, harness="poolhouse-agent", parent=lead)
    store.save(store.AgentTask(child.name, lead.name, node.board, "PLUMBING task", "/tmp/work", "Plumbing-Q4.gguf"))
    jobs.record(agent_task_record.JOB, pid=os.getpid(), home=store.folder(child.name))
    store.set_status(child.name, state, "alias")
    bridge = lead_bridge.Bridge(node.session(child), lead.name, child.name)
    node.session(lead).retire()
    return child, bridge


def test_with_no_lead_the_run_is_told_it_leads_itself_once_and_a_question_does_not_wait(lead_node):
    node, lead, _project = lead_node
    child, bridge = orphaned(node, lead)
    assert bridge.news().count("you are now your own lead") == 1
    assert bridge.news() == ""
    began = time.monotonic()
    said = bridge.ask("PLUMBING which file?")
    assert "you are now your own lead" in said and time.monotonic() - began < 30, said
    assert "recorded" in bridge.note("PLUMBING I chose main.py")
    assert [e["text"] for e in agent_task_record.every(child.name) if e["kind"] == "unanswered"] == ["PLUMBING which file?"]
    assert "your own lead" in agent_task_passes.brief_of(store.load(child.name))


def test_the_owners_message_reaches_a_run_whose_lead_has_ended(lead_node):
    node, lead, _project = lead_node
    child, bridge = orphaned(node, lead)
    tag = agent_task_steer.steer(child.name, "PLUMBING stop after the tests")
    heard = bridge.news()
    assert f"{lead_bridge.FROM_OWNER}\nPLUMBING stop after the tests\n{agent_task_record.SENT.format(tag=tag)}" in heard, heard
    assert "PLUMBING stop" not in bridge.news()


def test_the_steer_command_sends_the_owners_message_to_a_running_delegate(lead_node):
    node, lead, _project = lead_node
    child, bridge = orphaned(node, lead)
    assert agent_tasks.main(["steer", child.name, "PLUMBING from the command line"]) == 0
    assert "PLUMBING from the command line" in bridge.news()


def test_the_next_main_session_takes_the_run_over_is_told_once_and_answers_it(lead_node, monkeypatch):
    node, lead, _project = lead_node
    monkeypatch.setattr(lead_bridge, "POLL_S", 0.05)
    child, bridge = orphaned(node, lead)
    bridge.ask("PLUMBING open question")
    successor = node.member("successor", model="gpt-5.6", harness="codex")
    board_cli.waiting(node.session(successor))
    board_cli.waiting(node.session(successor))
    assert store.load(child.name).lead == successor.name
    [notice] = [e for e in node.session(successor).read(inbox=True).entries if "you lead" in e.text]
    assert child.name in notice.text and "PLUMBING open question" in notice.text and "\n" not in notice.text
    assert f"{successor.name} is your lead now" in bridge.news()
    got: list[str] = []
    asking = threading.Thread(target=lambda: got.append(bridge.ask("PLUMBING and now?")))
    asking.start()
    deadline, asked = time.time() + 20, []
    while not asked and time.time() < deadline:
        asked = [e for e in node.session(successor).read(inbox=True).entries if e.fields["type"] == "question"]
        time.sleep(0.05)
    node.session(successor).post(asked[0].sender, "answer", "PLUMBING go on")
    asking.join(20)
    assert got and got[0].startswith(f"{successor.name} answered:\nPLUMBING go on"), got


def test_handover_preserves_the_recorded_model_and_executor(lead_node):
    node, lead, _project = lead_node
    child, _bridge = orphaned(node, lead)
    store.keep(child.name, run={"harness": "opencode", "served": {"alias": "Qwen3.8-Flash-Next", "file": "Qwen3.8.gguf"}})
    successor = node.member("successor", model="gpt-5.6", harness="codex")
    session = node.session(successor)
    assert agent_task_lead.take_over(session) == [child.name]
    continued = agent_task_record.held(child.name, agent_task_record.LED)["session"]
    identity = next(agent for agent in session.agents() if agent.name == continued)
    assert (identity.model, identity.harness) == ("Qwen3.8-Flash-Next", "opencode")


def test_handover_without_model_evidence_does_not_inherit_the_new_leads_model(lead_node):
    node, lead, _project = lead_node
    child, _bridge = orphaned(node, lead)
    successor = node.member("successor", model="gpt-5.6", harness="codex")
    session = node.session(successor)
    assert agent_task_lead.take_over(session) == [child.name]
    continued = agent_task_record.held(child.name, agent_task_record.LED)["session"]
    identity = next(agent for agent in session.agents() if agent.name == continued)
    assert (identity.model, identity.model_state, identity.harness) == ("", "unknown", "unknown")
    kept = store.load(child.name)
    assert kept.inherit_model is False and kept.native[0] == ""
