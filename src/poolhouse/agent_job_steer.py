"""A message to a running agent: `steer` sends it as the session a command runs in, `from_person` as the person's own session for the app's
signed-in page. Only `from_person` gives a message the owner's label (`lead_bridge.FROM_OWNER`), by keeping its board id in the run's record
(`agent_job_record.OWNED`): which function sent it decides, never anything the caller or the message says of itself."""

from __future__ import annotations

import secrets

from poolhouse import agent_job_record, files
from poolhouse.board import person
from poolhouse.board.client import NodeError
from poolhouse.board.session import Session
from poolhouse.errors import Denied

__all__ = ["from_person", "steer"]


def from_person(name: str, text: str, *, owner: bool = True) -> str:
    """Send a person's ``text`` to running agent ``name``; for the app's signed-in page only. ``owner=False`` is a person on a pool device this
    one does not trust (`poolhouse.agent_devices`): it is delivered without the owner's label. The tag its delivery is known by."""
    board = str(agent_job_record.held(name, agent_job_record.RECORD)["board"])
    return _send(name, text, person.session(agent_job_record.folder(name), board=board), owner=owner)


def steer(name: str, text: str, sender: Session) -> str:
    """Send ``text`` to running agent ``name`` as ``sender``'s own message; the tag its delivery is known by."""
    return _send(name, text, sender, owner=False)


def _send(name: str, text: str, sender: Session, *, owner: bool) -> str:
    """Post ``text`` as ``sender`` and keep it in the run's record. It needs no live lead."""
    by = sender.whoami().name   # the node's word for the token, asked first: a token it refuses sends nothing
    tag = f"steer-{secrets.token_hex(6)}"
    to = str(agent_job_record.held(name, agent_job_record.LED).get("session") or name)
    with agent_job_record.owner_lock(name):
        try:
            sent = sender.post(to, "task", f"{text}\n{agent_job_record.SENT.format(tag=tag)}", subject=agent_job_record.STEERING)
        except (Denied, NodeError):   # the run's session ended with its lead's: the run's bridge takes it from the run's own folder
            _keep(name, agent_job_record.OUTBOX, "messages", {"tag": tag, "text": text, "sender": by, "owner": owner})
        else:
            if owner:
                _keep(name, agent_job_record.OWNED, "ids", sent["id"])
    agent_job_record.append(name, "steer", id=tag, text=text, sender=by, owner=owner)
    return tag


def _keep(name: str, file: str, key: str, value: object) -> None:
    """Add ``value`` to the list ``key`` of ``file`` in the run's folder, with `agent_job_record.owner_lock` held."""
    kept = agent_job_record.held(name, file).get(key, [])
    files.write_json(agent_job_record.folder(name) / file, {key: [*kept, value]})
