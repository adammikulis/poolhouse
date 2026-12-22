"""An agent whose lead has ended: it is its own lead and never waits, the owner's message still reaches it, and the next main session of the
board takes it over.

PLUMBING ONLY: the node, its board, the sessions and the records on disk (the test's own state root) are real; no model and no harness ran.
"""

from __future__ import annotations

import threading
import time

import pytest
from agent_job_kit import began

from poolhouse import (
    agent_job_lead,
    agent_job_passes,
    agent_job_record,
    agent_job_steer,
    agent_jobs,
    job_cli,
    lead_bridge,
)
from poolhouse.board import person, session as sessions
from poolhouse.workspace import board_cli, board_page

pytest_plugins = ["node_kit", "agent_job_kit"]

NAME = "claude-0a0a0a"


def running(node, lead, state="working"):
    """A run on the board under a live lead, and the bridge that hands it what is sent to it."""
    child = node.member(NAME, harness="poolhouse", parent=lead)
    agent_job_record.save(agent_job_record.AgentJob(child.name, lead.name, node.board, "PLUMBING task", "/tmp/work", "Plumbing-Q4.gguf"))
    began(child.name)
    if state in agent_job_record.LIVE:
        agent_job_record.set_phase(child.name, state, "alias")
    else:
        agent_job_record.end(child.name, state)
    return child, lead_bridge.Bridge(node.session(child), lead.name, child.name)


def orphaned(node, lead, state="working"):
    """A run on the board whose lead has then ended."""
    child, bridge = running(node, lead, state)
    node.session(lead).retire()
    return child, bridge


def sent_by(name):
    [sent] = [each for each in agent_job_record.every(name) if each["kind"] == "steer"]
    return sent["sender"], sent["owner"]


def test_with_no_lead_the_run_is_told_it_leads_itself_once_and_a_question_does_not_wait(lead_node):
    node, lead, _project = lead_node
    child, bridge = orphaned(node, lead)
    assert bridge.news().count("you are now your own lead") == 1
    assert bridge.news() == ""
    began = time.monotonic()
    said = bridge.ask("PLUMBING which file?")
    assert "you are now your own lead" in said and time.monotonic() - began < 30, said
    assert "recorded" in bridge.note("PLUMBING I chose main.py")
    assert [e["text"] for e in agent_job_record.every(child.name) if e["kind"] == "unanswered"] == ["PLUMBING which file?"]
    assert "your own lead" in agent_job_passes.brief_of(agent_job_record.load(child.name))


def test_the_owners_message_reaches_a_run_whose_lead_has_ended(lead_node):
    node, lead, _project = lead_node
    child, bridge = orphaned(node, lead)
    tag = agent_job_steer.from_person(child.name, "PLUMBING stop after the tests")
    heard = bridge.news()
    assert f"{lead_bridge.FROM_OWNER}\nPLUMBING stop after the tests\n{agent_job_record.SENT.format(tag=tag)}" in heard, heard
    assert "PLUMBING stop" not in bridge.news()


def test_the_leads_steer_command_sends_the_message_as_the_lead_and_never_as_the_owner(lead_node):
    node, lead, _project = lead_node
    child, bridge = running(node, lead)
    assert job_cli.main(["steer", child.name, "PLUMBING from the command line"]) == 0
    heard = bridge.news()
    assert heard.startswith(lead_bridge.FROM_LEAD.format(lead=lead.name) + "\nPLUMBING from the command line\n"), heard
    assert lead_bridge.FROM_OWNER not in heard, heard
    [real] = node.session(child).read(inbox=True).entries
    assert real.sender == lead.name
    assert sent_by(child.name) == (lead.name, False)


@pytest.mark.parametrize("led", [running, orphaned])
def test_another_agents_steer_command_sends_the_message_as_that_agents(lead_node, monkeypatch, led):
    node, lead, _project = lead_node
    child, bridge = led(node, lead)
    other = node.member("other-main", model="gpt-5.6", harness="claude-code")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", other.session)
    assert job_cli.main(["steer", child.name, "PLUMBING from another agent"]) == 0
    heard = bridge.news()
    assert "PLUMBING from another agent" in heard and lead_bridge.FROM_OWNER not in heard, heard
    assert f"[from agent {other.name}" in heard, heard
    assert sent_by(child.name) == (other.name, False)
    assert "PLUMBING from another" not in bridge.news()


@pytest.mark.parametrize("led", [running, orphaned])
def test_a_command_holding_the_persons_session_still_does_not_get_the_owners_label(lead_node, monkeypatch, led):
    node, lead, _project = lead_node
    child, bridge = led(node, lead)
    own = person.on(node.client, node.board)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv(sessions.TOKEN_ENV, own.token)
    assert job_cli.main(["steer", child.name, "PLUMBING with the token of the person"]) == 0
    heard = bridge.news()
    assert "PLUMBING with the token of the person" in heard and lead_bridge.FROM_OWNER not in heard, heard
    assert sent_by(child.name) == (own.name, False)


def test_the_next_main_session_takes_the_run_over_is_told_once_and_answers_it(lead_node, monkeypatch):
    node, lead, _project = lead_node
    monkeypatch.setattr(lead_bridge, "POLL_S", 0.05)
    child, bridge = orphaned(node, lead)
    bridge.ask("PLUMBING open question")
    successor = node.member("successor", model="gpt-5.6", harness="codex")
    board_cli.waiting(node.session(successor))
    board_cli.waiting(node.session(successor))
    assert agent_job_record.load(child.name).lead == successor.name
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


def test_the_persons_board_message_to_a_running_agent_reaches_it_as_the_owners_once(lead_node):
    node, lead, _project = lead_node
    child, bridge = running(node, lead)
    sent = board_page.post(node.session(node.member("a-person-window")), {"to": child.name, "body": "PLUMBING from the board's composer"})
    heard = bridge.news()
    assert heard.count("PLUMBING from the board's composer") == 1 and heard.startswith(lead_bridge.FROM_OWNER), heard
    assert bridge.news() == ""   # the plain copy in the person's thread is not a second message to the run: the bridge is all it reads
    assert sent["to"] == child.name and sent_by(child.name)[1] is True


def test_a_run_that_cannot_be_reached_fails_the_persons_message_before_anything_is_posted(lead_node, monkeypatch):
    node, lead, _project = lead_node
    child, _bridge = running(node, lead)

    def broken(name, text):
        raise KeyError("board")
    monkeypatch.setattr(agent_job_steer, "from_person", broken)
    with pytest.raises(ValueError, match="nothing was sent"):
        board_page.post(node.session(node.member("a-person-window")), {"to": child.name, "body": "PLUMBING once"})
    assert node.session(child).read(inbox=True).entries == []   # so the person's retry cannot send it twice


def test_the_persons_board_message_to_an_ended_agent_is_only_a_message(lead_node):
    node, lead, _project = lead_node
    child, _bridge = running(node, lead, state="done")
    board_page.post(node.session(node.member("a-person-window")), {"to": child.name, "body": "PLUMBING after it ended"})
    assert [each for each in agent_job_record.every(child.name) if each["kind"] == "steer"] == []


def test_handover_preserves_the_recorded_model_and_executor(lead_node):
    node, lead, _project = lead_node
    child, _bridge = orphaned(node, lead)
    agent_job_record.keep(child.name, run={"harness": "opencode", "served": {"alias": "Qwen3.8-Flash-Next", "file": "Qwen3.8.gguf"}})
    successor = node.member("successor", model="gpt-5.6", harness="codex")
    session = node.session(successor)
    assert agent_job_lead.take_over(session) == [child.name]
    continued = agent_job_record.held(child.name, agent_job_record.LED)["session"]
    identity = next(agent for agent in session.agents() if agent.name == continued)
    assert (identity.model, identity.harness) == ("Qwen3.8-Flash-Next", "opencode")


def test_handover_without_model_evidence_does_not_inherit_the_new_leads_model(lead_node):
    node, lead, _project = lead_node
    child, _bridge = orphaned(node, lead)
    successor = node.member("successor", model="gpt-5.6", harness="codex")
    session = node.session(successor)
    assert agent_job_lead.take_over(session) == [child.name]
    continued = agent_job_record.held(child.name, agent_job_record.LED)["session"]
    identity = next(agent for agent in session.agents() if agent.name == continued)
    assert (identity.model, identity.model_state, identity.harness) == ("", "unknown", "unknown")
    kept = agent_job_record.load(child.name)
    assert kept.inherit_model is False and kept.native[0] == ""
