"""A session on a board: the node's methods for one token, answered as small dataclasses."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import home, shellcalls
from poolhouse.board import credentials, place
from poolhouse.board.client import Client, Conflict, Denied, NodeError
from poolhouse.log import warn
from poolhouse.scopedflag import ScopedFlag

__all__ = ["AGENT_ENV", "SUBAGENT_ENV", "TOKEN_ENV", "UNKNOWN_TOKEN", "Agent", "Claim", "Entry", "Native", "Note", "Page", "Registration",
           "Sent", "Session", "connect", "device", "find", "refuse_unnamed_helper", "register", "register_native", "revive"]

AGENT_ENV = "POOLHOUSE_WORKSPACE_AGENT"
SUBAGENT_ENV = "POOLHOUSE_SUBAGENT"
"""The native id of the subagent a command runs for: the harness's PreToolUse hook sets it, and the board names the identity behind it."""
SUBAGENT_HARNESS = "claude-code"
PAGE = 1000
CHUNK = 256 * 1024
TOKEN_ENV = "POOLHOUSE_WORKSPACE_TOKEN"  # noqa: S105 - the name of a variable, not a credential
UNKNOWN_TOKEN = "the token is not known"  # noqa: S105 - the start of the node's sentence for a token it does not hold (`UNKNOWN_TOKEN` in node.rs)
VERDICTS = frozenset({"land_review", "job_review"})
"""The node methods that record a review verdict under the session's name."""
UNNAMED_HELPER = ("this is a helper's command in a shell that was not told it is the helper's, so the verdict would be recorded as the "
                  "session that started it, which could then accept its own work. Restart, resume or clear the session (compacting is "
                  "not enough) so its shells name helpers, or hand the review to the session that started you. If you are no helper, a "
                  "helper's call with this same command is unfinished: change the command's text, such as its note, and run it again")


@dataclass(frozen=True, slots=True)
class Entry:
    """One board entry as the node folded it. ``ref`` is the short id of a message of this device."""

    id: str
    ref: str
    kind: str
    sender: str
    foreign: bool
    channel: str
    fields: dict[str, Any]
    at_ms: int
    gone: bool = False
    counter: int = 0

    @property
    def text(self) -> str:
        return str(self.fields.get("body", ""))

    @property
    def origin(self) -> str:
        """The log this entry is in: the part of its id between the board and the sequence number."""
        return self.id.rsplit(":", 2)[-2]

    @property
    def number(self) -> int:
        """The sequence number of this entry in its log."""
        return int(self.id.rsplit(":", 1)[-1])


@dataclass(frozen=True, slots=True)
class Sent:
    """A message its sender wrote and whether every device that syncs the board holds it."""

    entry: Entry
    status: str


@dataclass(frozen=True, slots=True)
class Page:
    entries: list[Entry]
    cursor: dict[str, int]


@dataclass(frozen=True, slots=True)
class Agent:
    name: str
    parent: str
    family: str
    model: str
    model_state: str
    harness: str
    retired: bool
    seen_ms: int
    retired_reason: str = ""
    idle: bool = False
    person: bool = False
    """Whether the node marked this as the person's own session (`register_person`); no claim sets it."""
    provisional: bool = False
    """Whether the parent was read from native metadata and not proven by the parent's own token; it gates nothing."""


@dataclass(frozen=True, slots=True)
class Claim:
    kind: str
    key: str
    owner: str
    expires_in_s: int
    expiring_soon: bool
    lease: str
    pid: int
    changed: bool = True


@dataclass(frozen=True, slots=True)
class Note:
    id: str
    ref: str
    kind: str
    title: str
    body: str
    author: str
    source: str
    tags: list[str]
    trust: str
    stale: bool
    ttl_days: int
    supersedes: list[str]
    superseded_by: str
    verify_cmd: str
    last_verified: dict[str, Any] | None
    binding: bool = False


@dataclass(frozen=True, slots=True)
class Native:
    """A session as its harness knows it: the model it says it runs, the harness and its own session id."""

    model: str
    harness: str
    id: str
    inherit_model: bool = True
    """False keeps a missing model unknown instead of borrowing the parent's model."""

    def __post_init__(self) -> None:
        if type(self.inherit_model) is not bool:
            raise ValueError("inherit_model is a boolean")


@dataclass(frozen=True, slots=True)
class Registration:
    name: str
    token: str
    parent: str
    created: bool
    board: str


def _entry(raw: dict[str, Any]) -> Entry:
    seq = str(raw["seq"])
    return Entry(raw["id"], seq if not raw["foreign"] else raw["id"], raw["kind"], raw["sender"], raw["foreign"],
                 raw["channel"], raw["fields"], int(raw["hlc"][0]), bool(raw.get("gone", False)), int(raw["hlc"][1]))


def _agent(raw: dict[str, Any]) -> Agent:
    return Agent(raw["name"], raw["parent"], raw["family"], raw["model"], raw["model_state"], raw["harness"],
                 raw["retired"], raw["seen_ms"], raw.get("retired_reason", ""),
                 bool(raw.get("idle", False)), bool(raw.get("person", False)), bool(raw.get("provisional", False)))


def _claim(raw: dict[str, Any], changed: bool = True) -> Claim:
    return Claim(raw["kind"], raw["key"], raw["owner"], raw["expires_in_s"], raw["expiring_soon"], raw["lease"],
                 raw["pid"], changed)


def _note(raw: dict[str, Any]) -> Note:
    names = ("id", "ref", "kind", "title", "body", "author", "source", "tags", "trust", "stale", "ttl_days",
             "supersedes", "superseded_by", "verify_cmd", "last_verified")
    return Note(*(raw[n] for n in names))


def refuse_unnamed_helper(client: Client | None = None) -> None:
    """Raise `Denied` when this process runs a subagent's command in a shell that was not told it is the subagent's
    (`shellcalls.helper_above`), whatever form the command takes and whatever its environment says of the hooks' folder: what it
    records on the node of ``client`` (default this device's) would carry the name of the session that started the subagent."""
    helper = shellcalls.helper_above((client or Client(autostart=False)).state)
    if helper and helper != os.environ.get(SUBAGENT_ENV, "").strip():
        raise Denied("denied", UNNAMED_HELPER)


@dataclass(slots=True)
class Session:
    """The caller's token on one board of one node."""

    client: Client
    board: str
    token: str
    named: str = ""
    clock: Callable[[], float] = time.time
    renew: Callable[[], str] | None = None
    """Registers the harness's native session again and returns its new token: set for every session a client can name the native session
    of, so a token the node does not know (the session was retired idle or at an earlier end, or the token's process tree ended) is replaced
    by the next command, which is sent again once. Nobody is sent to a terminal, a phone or a person."""

    def _healed(self, send: Callable[[str], Any]) -> Any:
        """``send`` with the token; a token the node does not know is replaced once by `renew` and ``send`` is called again."""
        try:
            return send(self.token)
        except Denied as err:
            if self.renew is None or UNKNOWN_TOKEN not in str(err):
                raise
            self.token = self.renew()
            return send(self.token)

    def call(self, method: str, **params: Any) -> Any:
        """One node method as this session; a token the node does not know is replaced once by `renew` and the call sent again. A
        review verdict is recorded only where the caller is known (`refuse_unnamed_helper`)."""
        if method in VERDICTS:
            refuse_unnamed_helper(self.client)
        return self._healed(lambda token: self.client.call(method, self.board, token, **params))

    @property
    def name(self) -> str:
        """The name the node gives this token."""
        if not self.named:
            self.named = str(self.call("whoami")["name"])
        return self.named

    def whoami(self, model: str = "", harness: str = "") -> Agent:
        """Who the token is; ``model`` and ``harness`` record what the session says it runs on."""
        params = {k: v for k, v in (("model", model), ("harness", harness)) if v}
        got = self.call("whoami", **params)
        self.named = got["name"]
        return _agent(got["identity"])

    def agents(self, retired: bool = False) -> list[Agent]:
        return [_agent(a) for a in self.call("agents", retired=retired)["agents"]]

    def retire(self, target: str = "", reason: str = "") -> dict[str, Any]:
        """End ``target`` (default this session): its tokens, leases and name, and its subagents when it is a main session.

        ``reason`` is ``done`` (the default, an ordinary end) or, only for a subagent and by its parent, ``revoked``
        or ``forged``: an end for cause, which the reviews and the push check hold against the work it did.
        """
        return dict(self.call("retire", target=target, **({"reason": reason} if reason else {})))

    def register(self, native: Native) -> Registration:
        """Register a native session as a subagent of this token's owner."""
        return self._healed(lambda token: register(self.client, self.board, native, token))

    def post(self, to: str, kind: str, body: str, subject: str = "", reply_id: str = "") -> dict[str, Any]:
        """Write a message to ``#general``, ``#announcements``, a room or one session."""
        fields = {"type": kind, "to": to, "body": body, "subject": subject}
        if reply_id:
            fields["reply_id"] = reply_id
        return dict(self.call("post", kind="message", fields=fields))

    def post_file(self, to: str, body: str, file: dict[str, Any], reply_id: str = "") -> dict[str, Any]:
        """Write a message of type `file` carrying the description of a file the node already holds."""
        fields: dict[str, Any] = {"type": "file", "to": to, "body": body, "subject": "", "file": file}
        if reply_id:
            fields["reply_id"] = reply_id
        return dict(self.call("post", kind="message", fields=fields))

    def read(self, since: dict[str, int] | None = None, **filters: Any) -> Page:
        """Entries after ``since``; the page's cursor is the ``since`` of the next read of this question.

        ``filters`` are ``kind``, ``channel``, ``by`` (a sender), ``limit``, ``inbox`` (messages to this
        session and what its subscriptions send there), ``digest`` (what its digest subscriptions collected),
        ``mentions`` (messages that name this session), ``conversation`` (messages between this session
        and one other) and ``thread`` (a message and every reply to it or to a reply). ``head`` reads
        nothing and answers the cursor of now."""
        params = {("with" if k == "conversation" else k): v for k, v in filters.items() if v}
        if since:
            params["since"] = since
        got = self.call("read", **params)
        return Page([_entry(e) for e in got["entries"]], got["cursor"])

    def read_all(self, since: dict[str, int] | None = None, **filters: Any) -> list[Entry]:
        """Every entry the question matches after ``since``, read a page at a time, oldest first."""
        found: list[Entry] = []
        cursor: dict[str, int] = dict(since or {})
        while True:
            page = self.read(cursor, limit=PAGE, **filters)
            found += page.entries
            if len(page.entries) < PAGE:
                return found
            cursor = page.cursor

    def store(self, sealed: bytes) -> str:
        """Send sealed bytes to the node in chunks; the id the node keeps them under."""
        upload, sent = uuid.uuid4().hex, 0
        while True:
            chunk = sealed[sent:sent + CHUNK]
            got = self.call("file_put", upload=upload, offset=sent, total=len(sealed), data=chunk.hex())
            sent += len(chunk)
            if "blob" in got:
                return str(got["blob"])

    def fetch(self, blob: str) -> bytes:
        """The sealed bytes the node keeps as ``blob``, if this session may read a message that carries them."""
        out = bytearray()
        while True:
            got = self.call("file_get", blob=blob, offset=len(out))
            out += bytes.fromhex(got["data"])
            if len(out) >= got["size"] or not got["data"]:
                return bytes(out)

    def files(self) -> list[Entry]:
        """The file messages this session may read, oldest first, each marked `gone` when its file was deleted."""
        return self.read_all(files=True)

    def delete_file(self, handle: str) -> dict[str, Any]:
        """Delete a file at once: its bytes go to the node's trash for seven days and are then overwritten by the node itself."""
        return dict(self.call("file_delete", handle=handle))

    def restore_file(self, handle: str) -> dict[str, Any]:
        """Bring a deleted file back from the trash, while its seven days last."""
        return dict(self.call("file_restore", handle=handle))

    def status(self) -> dict[str, Any]:
        """What the node says of this board: its sessions, entries by kind and whether its logs are whole."""
        return dict(self.call("status")["board"])

    def scratch_new(self, folder: str, ttl_s: int = 0) -> str:
        """Make a private scratch folder; its absolute path."""
        return str(self.call("scratch_new", folder=folder, **({"ttl_s": ttl_s} if ttl_s else {}))["path"])

    def scratch_ls(self, owner: str = "") -> list[dict[str, Any]]:
        """The scratch folders of this session, or of a session below it, with size and expiry."""
        return list(self.call("scratch_ls", **({"owner": owner} if owner else {}))["folders"])

    def scratch_path(self, folder: str, relative: str = "", owner: str = "") -> str:
        """A path inside a scratch folder; refused when it would leave it."""
        params = {k: v for k, v in (("relative", relative), ("owner", owner)) if v}
        return str(self.call("scratch_path", folder=folder, **params)["path"])

    def scratch_rm(self, folder: str, owner: str = "") -> bool:
        """Delete a scratch folder; whether there was one."""
        return bool(self.call("scratch_rm", folder=folder, **({"owner": owner} if owner else {}))["removed"])

    def head(self) -> dict[str, int]:
        """The cursor of now: a read since it returns only what is written after."""
        return dict(self.call("read", head=True)["cursor"])

    def rooms(self) -> list[dict[str, Any]]:
        """The rooms this session may see, with whether it is a member."""
        return list(self.call("rooms")["rooms"])

    def room(self, op: str, name: str, who: str = "", title: str = "", private: bool = False) -> dict[str, Any]:
        """Make, join, leave or add ``who`` to the room ``name``."""
        params = {k: v for k, v in (("who", who), ("title", title), ("private", private)) if v}
        return dict(self.call("room", op=op, room=name, **params))

    def subscribe(self, stype: str, target: str = "", mode: str = "inbox", force: bool = False) -> dict[str, Any]:
        """Choose what reaches this session's inbox or digest: a room, thread, sender, kind or mentions."""
        return dict(self.call("subscribe", stype=stype, target=target, mode=mode, **({"force": True} if force else {})))

    def unsubscribe(self, stype: str, target: str = "") -> dict[str, Any]:
        """Drop one subscription; the messages stay."""
        return dict(self.call("unsubscribe", stype=stype, target=target))

    def subs(self) -> list[dict[str, Any]]:
        """This session's subscriptions."""
        return list(self.call("subs")["subs"])

    def outbox(self, limit: int = 0) -> list[Sent]:
        """The messages this session sent, oldest first, each `synced` or `provisional`."""
        got = self.call("outbox", **({"limit": limit} if limit else {}))
        return [Sent(_entry(e), e["status"]) for e in got["entries"]]

    def origin(self) -> str:
        """The id of this device's log of the board."""
        return str(self.call("status")["board"]["origin"])

    def hold(self, flagged: list[tuple[str, list[str]]]) -> dict[str, dict[str, Any]]:
        """Report entries whose text matched an injection pattern (id and marker names): the node keeps
        one record of each on this device. Answers each entry's quarantine record by entry id."""
        got = self.call("quarantine_hold", entries=[{"id": i, "flags": f} for i, f in flagged])
        return {item["id"]: item for item in got["items"]}

    def held(self) -> list[dict[str, Any]]:
        """The entries held on this device that this session may read, without their text."""
        return list(self.call("quarantine_list")["items"])

    def free(self, qid: str) -> dict[str, Any]:
        """Let the held entry ``qid`` be shown; only a session with that grant may."""
        return dict(self.call("quarantine_release", qid=qid)["item"])

    def note_add(self, kind: str, title: str, body: str, **extra: Any) -> dict[str, Any]:
        """Write a note; ``extra`` may hold ``source``, ``tags``, ``supersedes`` (note references),
        ``verify_cmd`` and ``ttl_days``."""
        return dict(self.call("post", kind="note", fields={"nkind": kind, "title": title, "body": body, **extra}))

    def notes(self, ref: str = "", query: str = "", kind: str = "", everything: bool = False, limit: int = 10) -> list[Note]:
        params = {k: v for k, v in (("ref", ref), ("query", query), ("kind", kind), ("all", everything)) if v}
        return [_note(n) for n in self.call("notes", limit=limit, **params)["notes"]]

    def note_verify(self, ref: str, exit_code: int, out_sha: str) -> Note:
        return _note(self.call("note_verify", note=ref, exit=exit_code, out_sha=out_sha)["notes"][0])

    def audit(self, event: str, subject: str, detail: str = "") -> None:
        """Tell the board of an event of this session: ``event`` is `agent.effort` or `authority.set_denied`."""
        self.call("audit_event", event=event, subject=subject, detail=detail)

    def claim(self, kind: str, key: str, ttl_s: int = 0, pid: int = 0, local: bool = False) -> Claim:
        """Take a claim; `Conflict` when another session holds it. A ``local`` claim waits only for this device's
        sessions: a pool-wide claim another device holds on the key does not keep it from being granted."""
        params = {k: v for k, v in (("ttl_s", ttl_s), ("pid", pid), ("local", local)) if v}
        try:
            got = self.call("claim", kind=kind, key=key, **params)
        except Denied as err:
            if " is held by " in str(err):
                raise Conflict(err.code, str(err)) from None
            raise
        return _claim(got["claim"], got["changed"])

    def reserve(self, resources: list[tuple[str, str]], ttl_s: int = 0, pid: int = 0) -> list[Claim]:
        """Take every one of ``resources`` (kind and key) or none, in one call of the node: `Conflict` when another
        session holds one of them, and nothing of the set is then taken."""
        params = {k: v for k, v in (("ttl_s", ttl_s), ("pid", pid)) if v}
        try:
            got = self.call("reserve", resources=[{"kind": kind, "key": key} for kind, key in dict.fromkeys(resources)], **params)
        except Denied as err:
            if " is held by " in str(err):
                raise Conflict(err.code, str(err)) from None
            raise
        return [_claim(c["claim"], c["changed"]) for c in got["claims"]]

    def release(self, kind: str, key: str, held_by: str = "") -> bool:
        """Give a claim up; ``held_by`` names a subagent of this session whose claim it frees."""
        params = {"held_by": held_by} if held_by else {}
        return bool(self.call("release", kind=kind, key=key, **params)["released"])

    def claims(self, kind: str = "") -> list[Claim]:
        return [_claim(c) for c in self.call("claims", **({"kind": kind} if kind else {}))["claims"]]

    def renew_claims(self, ttl_s: int) -> list[Claim]:
        """Extend every claim this session holds to ``ttl_s`` seconds from now."""
        for c in (c for c in self.claims() if c.owner == self.name):
            self.call("lease_renew", id=c.lease, ttl_s=ttl_s)
        return [c for c in self.claims() if c.owner == self.name]

    def cursor(self, question: str) -> dict[str, int]:
        return credentials.cursors(self.client.state, self.board, self._cursor_name()).get(question, {})

    def keep(self, question: str, cursor: dict[str, int]) -> None:
        credentials.remember(self.client.state, self.board, self._cursor_name(), question, cursor)

    def _cursor_name(self) -> str:
        self.named = str(self.call("whoami")["name"])
        return self.named


def register(client: Client, board: str, native: Native, parent_token: str = "", *, person: bool = False) -> Registration:
    """Register a native session on ``board`` (as a subagent of ``parent_token``'s owner when given);
    its token is kept in a private file for later commands. The node registers a main session from any process: one whose process tree
    ended moves to this one, a live sibling gets a token of its own, and a session it retired comes back under its name. ``person``
    registers the person's own session, which the node marks."""
    method, params = ("register_person", {"session": native.id, "proof": credentials.person_secret(client.state)}) if person else ("register", {"model": native.model, "harness": native.harness, "session": native.id})
    if not person and not native.inherit_model:
        params['inherit_model'] = False
    return _registered(client, board, method, params, parent_token)


def register_native(client: Client, board: str, native: Native, expected_parent: str = '') -> Registration:
    """Register this actual native context; the node derives parentage and no parent token is read. ``expected_parent`` is the parent a
    harness event names: the node refuses the registration when its own record of the child names another."""
    params = {'model': native.model, 'harness': native.harness, 'session': native.id, 'codex_home': codex_home()}
    if expected_parent:
        params['expected_parent'] = expected_parent
    if not native.inherit_model or not native.model:
        params['inherit_model'] = False
    return _registered(client, board, 'register_native', params)


def codex_home() -> str:
    """The Codex home the node reads this caller's native records from: the caller's own `CODEX_HOME`, else empty for the account's `~/.codex`.
    It is the caller's, never the node's environment, which whoever started the node chose; the registration proof binds it."""
    return os.environ.get('CODEX_HOME', '').strip()


def record_model(actor: Session, native: str) -> None:
    """Refresh this native Codex thread's configured model from its own record, which the node reads: claimed, never verified, and a
    refusal or an unreadable record cannot block the work that asked."""
    try:
        actor.call('whoami', session=native, codex_home=codex_home())
    except (NodeError, OSError, ValueError) as error:
        warn(f'Codex model metadata could not be recorded: {error}')


def _registered(client: Client, board: str, method: str, params: dict, parent_token: str = '') -> Registration:
    got = client.call(method, board, parent_token, **params)
    credentials.store(client.state, board, got["name"], got["token"], got["parent"])
    return Registration(got["name"], got["token"], got["parent"], got["created"], board)


def find(harness: str, native_id: str, *, cwd: Path | None = None, client: Client | None = None) -> str:
    """The name the node gave the native session ``native_id`` of ``harness`` on this directory's board,
    or an empty string when it has none; never creates a project or session."""
    node = client or Client()
    try:
        return str(node.call("session_lookup", place.existing(node, cwd), harness=harness, session=native_id)["name"])
    except Denied:
        return ""


def _subagent(node: Client, where: str, native: str, agent: str) -> Session:
    """The session of the subagent whose native id the harness put in $POOLHOUSE_SUBAGENT; a name given by `--agent` is not used."""
    try:
        name = str(node.call("session_lookup", where, harness=SUBAGENT_HARNESS, session=native)["name"])
    except Denied:
        name = ""
    if not name and (why := os.environ.get("POOLHOUSE_NO_IDENTITY", "")):
        raise Denied("denied", f"this shell has no workspace identity ({why}), so a workspace command in it is refused: run it again")
    if not name:
        raise Denied("denied", "this subagent has no name on the board, and a workspace command would run as the session "
                     "that started it: hand the result back in the final message")
    if agent and agent != name:
        warn(f"--agent {agent} is not you: running as {name}")

    def renew() -> str:
        """The subagent registered again by its parent, whose kept token the registration is made with."""
        parent = str(node.call("session_lookup", where, harness=SUBAGENT_HARNESS, session=native).get("parent", ""))
        if not parent:
            raise Denied("denied", f"{name} is a main session of the board, which a subagent does not register again")
        lead = Session(node, where, credentials.load(node.state, where, parent), parent, renew=_renewer(node, where, parent))
        return lead.register(Native("", SUBAGENT_HARNESS, native)).token
    return Session(node, where, credentials.load(node.state, where, name), name, renew=renew)


def _named(node: Client, where: str, agent: str) -> Session:
    """The session ``agent`` names; when it has no token and the environment names this session, that one. A main session the harness runs
    that has no token here is registered again from its native session id."""
    own = os.environ.get(AGENT_ENV, "")
    try:
        return Session(node, where, credentials.load(node.state, where, agent or own), agent or own, renew=_renewer(node, where, agent or own))
    except Denied:
        if (revived := revive(node, where, named=agent or own)) is not None and revived.name == (agent or own):
            return revived
        if not (agent and own and agent != own):
            raise
    warn(f"--agent {agent} is not a live session here: running as {own}")
    return Session(node, where, credentials.load(node.state, where, own), own, renew=_renewer(node, where, own))


NATIVE_SESSIONS = (("POOLHOUSE_SESSION_HARNESS", "POOLHOUSE_SESSION_ID"), ("", "CLAUDE_CODE_SESSION_ID"))
"""Environment variables that name the native session a process runs in: the harness, then the session id; an empty harness variable means Claude Code."""


def _native(node: Client, where: str) -> Session | None:
    """The session of the native session this process runs in, when the board has a name for it and its token is kept here."""
    for harness_env, id_env in NATIVE_SESSIONS:
        native = os.environ.get(id_env, "").strip()
        if not native:
            continue
        try:
            name = str(node.call("session_lookup", where, harness=os.environ.get(harness_env, "") or SUBAGENT_HARNESS,
                                 session=native)["name"])
            return Session(node, where, credentials.load(node.state, where, name), name, renew=_renewer(node, where, name))
        except Denied:
            continue
    return revive(node, where)


def _renewer(node: Client, where: str, name: str = "") -> Callable[[], str]:
    """What a session's `renew` calls: the token of the native session registered again. When ``name`` is given the session registered
    must be that one: a token kept for one session is never replaced by another's."""
    def renew() -> str:
        revived = revive(node, where, strict=True)
        if revived is None:
            raise Denied("denied", "this process runs as no native main session of a harness, so its session cannot be registered again")
        if name and revived.name != name:
            raise Denied("denied", f"this process runs as {revived.name}, not as {name}, whose token the node does not know")
        return revived.token
    return renew


def _kept_model(node: Client, name: str) -> str:
    """The model the node recorded for the session ``name`` on a board where this client keeps its token, or an empty string: a board that has
    not seen the session names it after the model it claims, so it is registered there with the model it has everywhere else."""
    for board in credentials.boards(node.state, name):
        try:
            return Session(node, board, credentials.load(node.state, board, name), name).whoami().model
        except (Denied, NodeError, OSError):
            continue
    return ""


_ONLY_EXISTING = ScopedFlag("poolhouse_only_existing_sessions")


def only_existing() -> AbstractContextManager[None]:
    """In this block `revive` registers nothing, so connecting finds a session and its kept token or none at all."""
    return _ONLY_EXISTING.held()


def revive(node: Client, where: str, *, strict: bool = False, named: str = "") -> Session | None:
    """The main session this process runs in, registered on ``where`` again from the native session id its harness set, or None when it runs in
    none (a subagent, a Codex thread and a process of no harness have no native main session to register).

    The node registers a main session from any process: a live session keeps its name and gets a token, one that ended or was retired idle comes
    back under its name, one whose process tree ended moves to this one and a live sibling gets a token of its own. What it refuses is a
    block placed on purpose (a session its parent ended for cause); ``strict`` raises that refusal, otherwise it is None here. On a board that
    has never seen the session the node names it after the model it claims: ``named`` is the name the caller expects, and the session is then
    registered with the model the node recorded for that name on another board, so it comes back under that name.
    """
    if _ONLY_EXISTING.is_set() or os.environ.get(SUBAGENT_ENV, "").strip() or os.environ.get("CODEX_THREAD_ID", "").strip():
        return None
    refused: Denied | None = None
    model = _kept_model(node, named) if named else ""
    for harness_env, id_env in NATIVE_SESSIONS:
        native = os.environ.get(id_env, "").strip()
        if not native:
            continue
        try:
            made = register(node, where, Native(model, os.environ.get(harness_env, "") or SUBAGENT_HARNESS, native))
        except Denied as err:
            refused = err
            continue
        return Session(node, where, made.token, made.name, renew=_renewer(node, where, made.name))
    if strict and refused is not None:
        raise refused
    return None


def _codex(node: Client, where: str, native: str, agent: str, token_file: str) -> Session:
    """Resolve this actual Codex actor, registering native root or child on first explicit workspace use.

    The node derives parentage from its own native record and checks the calling process lineage. Hooks remain optional.
    """
    try:
        name = str(node.call("session_lookup", where, harness="codex", session=native)["name"])
    except Denied:
        if (_ONLY_EXISTING.is_set() or agent or token_file or any(os.environ.get(key, '').strip()
                for key in (AGENT_ENV, TOKEN_ENV, SUBAGENT_ENV, *(identity for _, identity in NATIVE_SESSIONS)))):
            raise
        name = register_native(node, where, Native('', 'codex', native)).name
    def renew() -> str:
        return register_native(node, where, Native("", "codex", native)).token
    actor = Session(node, where, credentials.load(node.state, where, name), name, renew=renew)
    identity = actor.whoami()
    if identity.name != name or identity.harness != "codex" or identity.retired:
        raise Denied("denied", "native Codex session has no matching live registration")
    if any(named and named != name for named in (agent, os.environ.get(AGENT_ENV, ""))):
        raise Denied("denied", "workspace name conflicts with the native Codex session")
    if os.environ.get(SUBAGENT_ENV, "").strip():
        raise Denied("denied", "another harness's subagent context conflicts with the native Codex session")
    for harness_env, id_env in NATIVE_SESSIONS:
        if other := os.environ.get(id_env, "").strip():
            harness = os.environ.get(harness_env, "") or SUBAGENT_HARNESS
            if harness != "codex" or other != native:
                raise Denied("denied", "native session selectors conflict with the native Codex session")
    tokens = [os.environ.get(TOKEN_ENV, "").strip()]
    if token_file:
        tokens.append(home.expand(token_file).read_text(encoding="utf-8").strip())
    for token in filter(None, tokens):
        supplied = Session(node, where, token).whoami()
        if supplied.name != name or supplied.harness != "codex" or supplied.retired:
            raise Denied("denied", "provided credentials conflict with the native Codex session")
    record_model(actor, native)
    return actor


def device(client: Client | None = None, *, cwd: Path | None = None) -> Session:
    """The session for what belongs to this device and to no project (the tests it takes or sends, its pool): the caller's session on the project
    its directory is in, else its own session on the device's board (`place.DEVICE`), which the harness's native session id registers by itself the
    first time. No project is added and no directory needs to be one."""
    node = client or Client()
    try:
        place.at_path(node, cwd or Path.cwd())
    except Denied:
        return connect(board=place.DEVICE, client=node)
    return connect(cwd=cwd, client=node)


def connect(*, token_file: str = "", agent: str = "", board: str = "", cwd: Path | None = None,
            client: Client | None = None) -> Session:
    """Connect on an existing project or selected board without creating a project.
    Codex resolves its native thread first (a proven root registers on first use without hooks)
    and requires supplied selectors to match. Other harnesses use their subagent context, token file,
    named workspace session, token environment or registered native session, in that order.
    """
    node = client or Client()
    where = place.existing(node, cwd, board)
    if native := os.environ.get("CODEX_THREAD_ID", "").strip():
        return _codex(node, where, native, agent, token_file)
    if native := os.environ.get(SUBAGENT_ENV, "").strip():
        return _subagent(node, where, native, agent)
    if token_file:
        named = agent or os.environ.get(AGENT_ENV, "")
        return Session(node, where, home.expand(token_file).read_text(encoding="utf-8").strip(), named,
                       renew=_renewer(node, where, named) if named else None)
    if agent or os.environ.get(AGENT_ENV, ""):
        return _named(node, where, agent)
    if os.environ.get(TOKEN_ENV, "").strip():
        return Session(node, where, os.environ[TOKEN_ENV].strip(), "")
    if found := _native(node, where):
        return found
    raise Denied("denied", "no token: run as a registered session ($POOLHOUSE_WORKSPACE_AGENT) or give --token-file")
