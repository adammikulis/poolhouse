"""The owner's message from the app's Agents view to a running agent. It is posted as the lead's session, whose messages the agent already
reads after a tool call, and its board id is kept in the run's record: only that id gives it the owner's label (`lead_bridge.FROM_OWNER`)."""

from __future__ import annotations

import secrets

from poolhouse import agent_task_record, files
from poolhouse.board import credentials
from poolhouse.board.client import Client, NodeError
from poolhouse.board.session import Session
from poolhouse.errors import Denied
from poolhouse.node_health import default_state

__all__ = ["steer"]


def steer(name: str, text: str) -> str:
    """Send the owner's ``text`` to running agent ``name`` and keep it in its record; the tag its delivery is known by. It needs no live lead."""
    record = agent_task_record.held(name, "record.json")
    board, lead = str(record["board"]), str(record["lead"])
    state = default_state()
    tag = f"owner-{secrets.token_hex(6)}"
    to = str(agent_task_record.held(name, agent_task_record.LED).get("session") or name)
    with agent_task_record.owner_lock(name):
        try:
            session = Session(Client(state), board, credentials.load(state, board, lead), lead)
            sent = session.post(to, "task", f"{text}\n{agent_task_record.SENT.format(tag=tag)}", subject="owner")
            held, key, value = agent_task_record.OWNED, "ids", sent["id"]
        except (Denied, NodeError):   # no live lead's session can carry it: the run's bridge takes it from the run's own folder
            held, key, value = agent_task_record.OUTBOX, "messages", {"tag": tag, "text": text}
        kept = agent_task_record.held(name, held).get(key, [])
        files.write_json(agent_task_record.folder(name) / held, {key: [*kept, value]})
    agent_task_record.append(name, "steer", id=tag, text=text)
    return tag
