"""The owner's message from the app's Delegates view to a running delegate. It is posted as the lead's session, whose messages the delegate already
reads after a tool call, and its board id is kept in the run's record: only that id gives it the owner's label (`lead_bridge.FROM_OWNER`)."""

from __future__ import annotations

import secrets

from poolhouse import delegate_record, files
from poolhouse.board import credentials
from poolhouse.board.client import Client, NodeError
from poolhouse.board.session import Session
from poolhouse.errors import Denied
from poolhouse.node_health import default_state

__all__ = ["steer"]


def steer(name: str, text: str) -> str:
    """Send the owner's ``text`` to running delegate ``name`` and keep it in its record; the tag its delivery is known by. ValueError, with the
    reason, when the board did not take it."""
    record = delegate_record.held(name, "record.json")
    board, lead = str(record["board"]), str(record["lead"])
    state = default_state()
    tag = f"owner-{secrets.token_hex(6)}"
    try:
        session = Session(Client(state), board, credentials.load(state, board, lead), lead)
        with delegate_record.owner_lock(name):
            sent = session.post(name, "task", f"{text}\n{delegate_record.SENT.format(tag=tag)}", subject="owner")
            ids = delegate_record.held(name, delegate_record.OWNED).get("ids", [])
            files.write_json(delegate_record.folder(name) / delegate_record.OWNED, {"ids": [*ids, sent["id"]]})
    except (Denied, NodeError) as why:
        raise ValueError(str(why)) from why
    delegate_record.append(name, "steer", id=tag, text=text)
    return tag
