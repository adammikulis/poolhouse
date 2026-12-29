"""A person's view of the agent runs on their other pool devices, over the daemons the pool's members already reach each other by. The same
questions carry the actions that wait for a phone: what waits (`approvals`), which actions wait (`choose`) and an answer (`decide`).

The device that runs the agents (`answer`, ``POST /agent-runs``) answers only when, at every request: it arrived over the pool's mutual TLS from
an active member; it carries a key whose digest a **person's session** of a device wrote on the device board, naming the asking device (only the
node's person registration gives the harness `board.person.HARNESS`, and the key lives in the asking daemon's memory); and the run's project is
one this device's sharing gives that device now (`poolhouse project share`, taken back by `project unshare` or `pool remove`). The asking device
need not hold the project.

`Asking` is the other half, in the daemon of the device the person is on. `listing`, `shown`, `steer`, `stop` and `start` are what a page does to
a run, on this device and for another one alike.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any

from poolhouse import agent_job_record, agent_job_steer, agent_jobs, jobs
from poolhouse.board import person, person_key, place, session as sessions
from poolhouse.board.client import Client, NodeError
from poolhouse.errors import Error
from poolhouse.fleet import remote

__all__ = ["ENDED", "MOST", "Asking", "Refused", "answer", "client_of", "listing", "projects", "shown", "start", "steer", "stop"]

KEYS = "#general"
"""The channel of the device board where a person's session writes the digest of its app's key: a room would have to be made and joined on both devices."""
MOST = 4000
"""The characters of one message or task, which is what the record keeps of a text."""
ENDED = "This run has ended and cannot be steered."
REFUSED = "this device's agent runs are shown to a person on a device that was given the project"
APPROVALS = ("approvals", "choose", "decide")
"""The questions a phone asks a computer about the requests that wait for it."""
SYNC_S = 10.0
"""How long a key that is not on this device's board yet is waited for."""
_PUBLISHED: dict[str, str] = {}
"""The app key of this process, by the node state it was published through."""


class Refused(Exception):
    """A question that is not answered, with the status and the words."""

    def __init__(self, status: int, why: str) -> None:
        super().__init__(why)
        self.status, self.why = status, why


def client_of(state: Path) -> Client:
    return Client(state, person=person_key.provider(state))


def _digest(device: str, key: str) -> str:
    return "app-key " + hashlib.sha256(f"poolhouse/app-key/v1\n{device}\n{key}".encode()).hexdigest()


def projects(client: Client) -> list[dict[str, str]]:
    """The projects this computer has a folder of, as ``{board, name, folder}``."""
    found = []
    for row in client.call("project_list"):
        for source in row["sources"]:
            if source["kind"] in ("git", "folder"):
                folder = str(source["path"]).removeprefix(chr(92) * 2 + "?" + chr(92))
                found.append({"board": str(row["id"]), "name": Path(folder).name, "folder": folder})
                break
    return found


def _board(name: str) -> str:
    return str(agent_job_record.held(name, agent_job_record.RECORD).get("board") or "")


def listing(boards: set[str] | None = None) -> list[dict[str, Any]]:
    """The runs a page lists, running ones first; only those of ``boards`` when some are given."""
    runs = [run for run in agent_job_record.runs() if boards is None or _board(run["name"]) in boards]
    return sorted(runs, key=lambda run: not run["live"])


def shown(name: str, after: str = "0", boards: set[str] | None = None) -> dict[str, Any]:
    """One run and the next events of its record; `Refused` for no such run, or one of a project outside ``boards``."""
    seen = agent_job_record.view(name) if agent_job_record.NAME.fullmatch(name) else {}
    if not seen or (boards is not None and _board(name) not in boards):
        raise Refused(404, "no such agent run")
    events, following, more = agent_job_record.read(name, int(after) if after.isdecimal() and len(after) < 16 else 0)
    return {"run": seen, "events": events, "next": following, "more": more}


def _text(value: object, what: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > MOST:
        raise Refused(400, f"write a {what} of at most {MOST} characters")
    return text


def steer(name: str, value: object, *, owner: bool = True, device: str = "") -> dict[str, Any]:
    text = _text(value, "message")
    if not shown(name)["run"]["live"]:
        raise Refused(409, ENDED)
    if device and not owner:
        text = f"From a person on the pool device {device}: {text}"[:MOST]
    try:
        return {"sent": agent_job_steer.from_person(name, text, owner=owner)}
    except (Error, OSError, ValueError, KeyError) as why:
        raise Refused(502, f"not sent: {why}") from None


def stop(name: str, by: str = "a person") -> dict[str, Any]:
    if not shown(name)["run"]["live"]:
        raise Refused(409, "This run has already ended.")
    try:
        code = agent_jobs.stop(argparse.Namespace(name=name, why=f"stopped by {by}"))
    except (Error, NodeError, OSError, ValueError, RuntimeError) as why:
        raise Refused(502, f"not stopped: {why}") from None
    return {"stopped": not code}


def start(client: Client, board: str, task: object, *, edit: bool = False) -> dict[str, Any]:
    """Start an agent on ``task`` in the folder of the project ``board``, by the command a person would type."""
    text = _text(task, "task")
    folder = next((each["folder"] for each in projects(client) if each["board"] == board), "")
    if not folder:
        raise Refused(404, "this computer has no folder of that project")
    argv = jobs.module_command("poolhouse.cli", ["job", "start", "--task", text, "--project", folder, *(["--edit"] if edit else [])],
                               same_interpreter=True)
    inherited = (sessions.AGENT_ENV, sessions.TOKEN_ENV, sessions.SUBAGENT_ENV, place.BOARD_ENV)
    env = {name: value for name, value in os.environ.items() if name not in inherited}
    try:
        ran = subprocess.run(argv, cwd=folder, env=env, capture_output=True, text=True, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired) as why:
        raise Refused(502, f"not started: {why}") from None
    said = agent_job_record.cleaned((ran.stdout + ran.stderr).strip(), 1000, tail=True)
    if ran.returncode:
        raise Refused(502, f"not started: {said}")
    return {"started": said}


# -- the device that runs the agents ------------------------------------------------------

def _written(session: sessions.Session, wanted: str) -> bool:
    """Whether a person's session of another device wrote ``wanted`` on the device board."""
    mine = [e.sender for e in session.read_all(kind="message", channel=KEYS) if e.foreign and e.text == wanted]
    if not mine:
        return False
    people = {e.sender for e in session.read_all(kind="identity")
              if e.foreign and e.fields.get("harness") == person.HARNESS}
    return any(sender in people for sender in mine)


def _asker(client: Client, device: str, key: object) -> dict[str, Any]:
    """The pool's row of the device that asks, once its person's key is shown to be published; `Refused` otherwise."""
    row = next((m for m in client.call("pool_status")["members"]
                if m["fingerprint"] == device and m["status"] == "active" and not m["self"]), None)
    if row is None or not isinstance(key, str) or len(key) != 64:
        raise Refused(403, REFUSED)
    session, wanted = person.on(client, place.DEVICE), _digest(device, key)
    deadline = time.monotonic() + SYNC_S
    while not _written(session, wanted):   # the first question of a device may arrive before its entry has synced here
        if time.monotonic() > deadline:
            raise Refused(403, REFUSED)
        session.call("sync_now")
        time.sleep(0.25)
    return dict(row)


def _asked(client: Client, asked: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    boards, op, name = set(row["given"]) - {place.DEVICE}, asked.get("op"), str(asked.get("name") or "")
    if op in APPROVALS:
        if not boards:   # a phone answers for a computer that gave it a project
            raise Refused(403, REFUSED)
        return _approvals(client, asked, row)
    if op == "list":
        given = [{"board": each["board"], "name": each["name"]} for each in projects(client) if each["board"] in boards]
        return {"runs": listing(boards), "projects": given}
    if op == "start":
        if asked.get("project") not in boards:
            raise Refused(403, REFUSED)
        return start(client, str(asked["project"]), asked.get("task"), edit=asked.get("edit") is True)
    seen = shown(name, str(asked.get("after") or "0"), boards)   # the one check that the run is of a given project
    if op == "read":
        return seen
    if op == "steer":
        return steer(name, asked.get("text"), owner=bool(row.get("trusted")), device=str(row.get("name") or ""))
    if op == "stop":
        return stop(name, f"a person on {row.get('name')}")
    raise Refused(400, "no such question")


def _approvals(client: Client, asked: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """What waits for the asking phone on this computer, its choices and its decisions (`poolhouse_node::approvals::waits`). The node checks
    the phone's signature on everything that changes; the person's session only carries it."""
    op, session = asked["op"], person.on(client, place.DEVICE)
    try:
        if op == "choose":
            session.call("approval_waits_set", device=row["fingerprint"], public=asked.get("public"), actions=asked.get("actions"),
                         at_ms=asked.get("at_ms"), sig=asked.get("sig"))
        elif op == "decide":
            named = {name: str(asked[name]) for name in ("id", "decision", "sig", "pick") if asked.get(name)}
            session.call("approval_decide", **named, key=str(asked.get("signer") or ""))   # `key` is the asking app's own
        waits = session.call("approval_waits")
        phones = bool(waits["approver"]) and waits["approver"]["device"] == row["fingerprint"]
        pending = session.call("approval_pending")["approvals"] if phones else []
    except NodeError as why:
        raise Refused(409, str(why)) from None
    return {**waits, "approvals": pending}


def answer(handler: Any, body: bytes) -> bool:
    """``POST /agent-runs`` of the daemon's request handler, once it has screened the request."""
    try:
        member = handler._requester()
        if not member:
            raise Refused(403, REFUSED)
        try:
            asked = json.loads(body or b"{}")
        except ValueError:
            asked = None
        if not isinstance(asked, dict):
            raise Refused(400, "the body is not a JSON object")
        client = client_of(handler._roster.state)
        row = _asker(client, handler._roster.authorize(member).device, asked.get("key"))
        handler._send(200, _asked(client, asked, row))
    except Refused as no:
        handler._send(no.status, {"error": no.why})
    except (PermissionError, NodeError, Error, OSError) as why:
        handler._send(403, {"error": str(why)})
    return True


# -- the device the person is on ----------------------------------------------------------

class Asking:
    """The other devices of ``pool``, asked for a person of this one. Only the app's signed-in page makes one."""

    def __init__(self, pool: Any, identity: Any = None) -> None:
        self.pool, self.identity = pool, identity

    def devices(self) -> list[Any]:
        """The other devices whose daemon the node authorizes, as its service rows."""
        own = self.pool.own(self.identity).device
        return [row for row in self.pool.services() if row.device != own and row.answers]

    def _key(self) -> str:
        """This process's app key, written as its digest on the device board by the person's session the first time."""
        state = str(self.pool.state)
        if state not in _PUBLISHED:
            client = client_of(self.pool.state)
            key = secrets.token_hex(32)
            session = person.on(client, place.DEVICE)
            session.post(KEYS, "note", _digest(client.call("pool_status")["fingerprint"], key))
            session.call("sync_now")
            _PUBLISHED[state] = key
        return _PUBLISHED[state]

    def ask(self, device: str, question: dict[str, Any]) -> dict[str, Any]:
        """What the device ``device`` answers to ``question``; `Refused` with its words when it does not."""
        row = next((row for row in self.devices() if row.device == device), None)
        if row is None:
            raise Refused(404, "no other device of this pool answers under that name")
        try:
            member = remote.Member.from_binding(row, pool=self.pool, identity=self.identity, timeout=200)
            return member.agent_runs({**question, "key": self._key()})
        except remote.MemberError as why:
            try:
                said = json.loads(why.body or "{}").get("error")
            except (ValueError, AttributeError):
                said = ""
            raise Refused(why.status or 502, said or str(why)) from None
        except (PermissionError, NodeError, Error, OSError) as why:
            raise Refused(502, str(why)) from None

    def everywhere(self) -> list[dict[str, Any]]:
        """Each other device with the runs and projects it gives this one, or why it gave none."""
        found = []
        for row in self.devices():
            try:
                told = self.ask(row.device, {"op": "list"})
            except Refused as no:
                told = {"runs": [], "projects": [], "error": no.why}
            found.append(_listed(row, told))
        return found


def _listed(row: Any, told: dict[str, Any]) -> dict[str, Any]:
    """What the page is given of one device's answer: the pool's own word for which device it is, and of what it said only runs and projects
    whose names can be no part of a route's path."""
    def kept(key: str, named: str, *texts: str) -> list[dict[str, Any]]:
        rows = told.get(key)
        return [each for each in (rows if isinstance(rows, list) else [])
                if isinstance(each, dict) and isinstance(each.get(named), str) and agent_job_record.NAME.fullmatch(each[named])
                and all(isinstance(each.get(text), str) for text in texts)]
    error = {"error": told["error"]} if isinstance(told.get("error"), str) else {}
    return {"device": row.device, "name": row.name, "runs": kept("runs", "name", "task", "detail"),
            "projects": kept("projects", "board", "name"), **error}
