"""Every agent as a session: found from transcripts, agent job records and the board, each saying how a message reaches it."""

from __future__ import annotations

import json
import os
import time

import pytest
from phone_kit import Key, linked

from poolhouse import agent_job_record
from poolhouse.fleet.phone.sessions import Sessions
from poolhouse.fleet.phone.stream import Streams
from poolhouse.phone_mailbox import Refused, Store

LEAD = "11111111-2222-3333-4444-555555555555"
MAIN = f"claude-{LEAD}"
SUB = f"subagent-{LEAD}-a1b2c3"


def _line(kind, content, **more):
    return json.dumps({"type": kind, "timestamp": "2026-11-27T10:00:00Z", "message": {"role": kind, "content": content,
                                                                                   "model": "claude-x"}, **more}) + "\n"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "claude" / "projects"
    folder = root / "-work-project"
    (folder / LEAD / "subagents").mkdir(parents=True)
    lead = folder / f"{LEAD}.jsonl"
    lead.write_text(
        _line("user", "make the app", cwd=str(project))
        + _line("user", "<task-notification>ended</task-notification>")
        + _line("assistant", [{"type": "thinking", "thinking": "hidden"}, {"type": "text", "text": "Starting now."},
                              {"type": "tool_use", "name": "Bash", "input": {"description": "Run the tests", "command": "x"}}])
        + _line("user", [{"type": "tool_result", "is_error": True, "content": "boom"}])
        + _line("assistant", "a subagent line", isSidechain=True)
        + json.dumps({"type": "ai-title", "aiTitle": "Build the app"}) + "\n"
        + json.dumps({"type": "agent-name", "agentName": "claude-db43eb"}) + "\n")
    sub = folder / LEAD / "subagents" / "agent-a1b2c3.jsonl"
    sub.write_text(_line("user", "write the server", isSidechain=True, agentId="a1b2c3", cwd=str(project))
                   + _line("assistant", [{"type": "text", "text": "Server written."}], isSidechain=True))
    sub.with_suffix(".meta.json").write_text(json.dumps({"description": "Computer side", "agentType": "branch-worker"}))
    store = Store(tmp_path / "phones")
    sessions = Sessions(store, lambda: "Studio", transcript_root=root)
    return store, sessions, project, lead


def _rows(sessions):
    return {row["id"]: row for row in sessions.list()}


def test_sessions_and_subagents_are_found_without_being_registered(world):
    _store, sessions, _project, _lead = world
    rows = _rows(sessions)
    assert (rows[MAIN]["kind"], rows[MAIN]["title"], rows[MAIN]["agent"], rows[MAIN]["project"]) == (
        "claude", "Build the app", "claude-db43eb", "project")
    assert (rows[SUB]["kind"], rows[SUB]["parent"], rows[SUB]["title"]) == ("subagent", MAIN, "Computer side")
    assert rows[SUB]["last_text"] == "Server written."


def test_history_shows_what_was_said_and_run_then_only_what_is_new(world):
    _store, sessions, _project, lead = world
    first = sessions.events(MAIN)
    assert [(e["type"], e.get("text")) for e in first["events"]] == [
        ("prompt", "make the app"), ("reply", "Starting now."), ("progress", "Bash Run the tests"), ("progress", "That tool call failed.")]
    assert len({e["id"] for e in first["events"]}) == 4
    assert sessions.events(MAIN, first["next"])["events"] == []
    with lead.open("a") as handle:
        handle.write(_line("assistant", "Done.") + '{"type": "assistant", "mess')
    later = sessions.events(MAIN, first["next"])
    assert [e["text"] for e in later["events"]] == ["Done."]
    assert [e["type"] for e in sessions.events(SUB)["events"]] == ["prompt", "reply"]
    with pytest.raises(Refused, match="cursor"):
        sessions.events(MAIN, "t1")


def test_credentials_in_a_transcript_do_not_reach_the_phone(world):
    _store, sessions, _project, lead = world
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2
    with lead.open("a") as handle:
        handle.write(_line("assistant", f"the token is {secret}"))
    assert secret not in json.dumps(sessions.events(MAIN))


def test_how_a_message_reaches_a_session_depends_on_what_its_hooks_say(world):
    store, sessions, project, _lead = world
    assert _rows(sessions)[MAIN]["mode"] == "none"
    assert "Connect" in _rows(sessions)[MAIN]["note"]
    store.project(os.path.realpath(project), True)
    assert _rows(sessions)[MAIN]["mode"] == "next_turn"
    store.report(MAIN, connected=True, state="working")
    assert _rows(sessions)[MAIN]["mode"] == "next_step"
    store.report(MAIN, connected=True, state="idle", listener={"pid": os.getpid(), "id": "x"})
    assert (_rows(sessions)[MAIN]["mode"], _rows(sessions)[MAIN]["state"]) == ("wake", "idle")
    time.sleep(0.01)
    old = time.time() - 60
    os.utime(_lead, (old, old))
    store.report(MAIN, state="ended", listener={})
    assert (_rows(sessions)[MAIN]["mode"], _rows(sessions)[MAIN]["state"]) == ("none", "ended")


def test_a_finished_subagent_is_reached_through_its_lead(world):
    store, sessions, _project, _lead = world
    key = linked(store)
    assert _rows(sessions)[SUB]["mode"] == "none"   # its lead cannot be reached yet
    store.report(MAIN, connected=True, state="idle", listener={"pid": os.getpid(), "id": "x"})
    assert _rows(sessions)[SUB]["mode"] == "via_parent"
    sent = sessions.send(SUB, key.message(SUB, "what is left?"))
    assert sent["mode"] == "via_parent"
    assert store.session(SUB)["state"] == "ended" and store.session(SUB)["parent"] == MAIN
    store.report(SUB, state="working")
    assert _rows(sessions)[SUB]["mode"] == "next_step"


def test_a_session_that_can_take_nothing_says_why(world):
    store, sessions, _project, _lead = world
    key = linked(store)
    with pytest.raises(Refused, match="Connect"):
        sessions.send(MAIN, key.message(MAIN, "hi"))
    with pytest.raises(LookupError):
        sessions.send("claude-missing", key.message("claude-missing", "hi"))
    assert store.waiting(MAIN) == 0


def test_board_agents_are_listed_with_why_they_take_nothing(world):
    _store, sessions, _project, _lead = world
    sessions.agents = lambda: [{"name": "codex-1", "harness": "codex", "seen": time.time()},
                               {"name": "claude-db43eb", "harness": "claude-code", "seen": time.time()},
                               {"name": "far-2", "harness": "claude-code", "seen": time.time(), "this_computer": False}]
    rows = _rows(sessions)
    assert rows["agent-codex-1"]["mode"] == "none" and "kind of agent" in rows["agent-codex-1"]["note"]
    assert "agent-claude-db43eb" not in rows
    assert "another computer" in rows["agent-far-2"]["note"]


def _agent_job(name, state):
    folder = agent_job_record.folder(name)
    folder.mkdir(parents=True)
    (folder / agent_job_record.RECORD).write_text(json.dumps({"name": name, "task": "audit the code", "started": time.time(),
                                                              "lead": "claude-x", "model": "/m/model.gguf"}))
    (folder / "status.json").write_text(json.dumps({"state": state, "beat": time.time()}))


def test_agent_jobs_are_sessions_that_take_a_message_while_they_run(world, monkeypatch):
    _store, sessions, _project, _lead = world
    monkeypatch.setattr(agent_job_record, "alive", lambda *a, **k: True)
    _agent_job("one", "working")
    _agent_job("three", "done")
    rows = _rows(sessions)
    assert [rows[f"delegate-{n}"]["mode"] for n in ("one", "three")] == ["none", "none"]   # nothing to send it with
    sessions.steer = lambda name, text: "steer-0123456789ab"
    rows = _rows(sessions)
    assert [rows[f"delegate-{n}"]["mode"] for n in ("one", "three")] == ["next_step", "none"]
    agent_job_record.append("one", "text", text="I found two problems.")
    assert [e["text"] for e in sessions.events("delegate-one")["events"]] == ["I found two problems."]


def test_a_running_agent_job_gets_the_phones_message_as_the_owners_and_shows_its_delivery(world, monkeypatch):
    store, sessions, _project, _lead = world
    monkeypatch.setattr(agent_job_record, "alive", lambda *a, **k: True)
    _agent_job("one", "working")
    key = linked(store)
    sent = []

    def steer(name, text):   # `agent_job_steer.from_person`'s record of what it sent, without a board (plumbing only)
        sent.append((name, text))
        agent_job_record.append(name, "steer", id="steer-0123456789ab", text=text, sender="owner", owner=True)
        return "steer-0123456789ab"

    sessions.steer = steer
    with pytest.raises(Refused, match="not for a message to this session"):
        sessions.send("delegate-one", key.message("delegate-two", "stop at two files"))
    assert sessions.send("delegate-one", key.message("delegate-one", "stop at two files"))["message"] == "steer-0123456789ab"
    assert sent == [("one", "stop at two files")]
    agent_job_record.append("one", "steered", id="steer-0123456789ab")
    events = sessions.events("delegate-one")["events"]
    assert [(e["type"], e.get("message")) for e in events] == [("message", "steer-0123456789ab"), ("delivered", "steer-0123456789ab")]


def test_a_stream_carries_each_new_event_and_ends_when_the_phone_is_removed(world):
    store, sessions, _project, lead = world
    key = linked(store)
    steps = iter(["write", "wait", "remove", "never"])

    def sleep(_seconds):
        step = next(steps)
        if step == "write":
            with lead.open("a") as handle:
                handle.write(_line("assistant", "Fresh words."))
            os.utime(lead)
        if step == "remove":
            store.unlink(key.phone)

    ui = type("Page", (), {"runner": None, "serving": None})()
    computer = type("Computer", (), {"sessions": sessions, "store": store, "ui": ui})()
    streams = Streams(computer, sleep=sleep)
    got = b"".join(streams.open(key.phone)).decode()
    assert '"Fresh words."' in got and got.count("Fresh words.") == 1
    assert "make the app" not in got   # only what is new
    assert streams._open[key.phone] == 0
    Key()
