"""An action a person chose on their phone waits on the computer until the phone approves it, between two real nodes: the choice, the list,
the notification's file and the answers go over the computer's daemon on the pool's own connection (`agent_devices`), and the agent asks
as `approval request` asks.

PLUMBING ONLY: nodes, daemon, certificates, boards and grants are real; the phone's key is a P-256 key made in the test where a phone holds
one in Android Keystore, and no model and no harness ran.
"""

import json
import time

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from service_kit import node_binary, two_nodes  # noqa: F401  (fixtures)
from test_agent_devices import a_run, give, pooled  # noqa: F401  (pooled is a fixture)

from poolhouse import agent_devices, phone_approvals
from poolhouse.board import autoapprove, grants, person, place, session as sessions
from poolhouse.board.approval import Ask
from poolhouse.board.client import NodeError
from poolhouse.fleet import service_pool


class PhoneKey:
    """The signatures the phone's key makes (`app/android/core`, `Signed`)."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        point = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.public, self.fingerprint = point.hex(), grants.fingerprint(point)

    def sign(self, domain, body):
        return self.key.sign(f"poolhouse/{domain}/v1\n{grants.canonical(body)}".encode(), ec.ECDSA(hashes.SHA256())).hex()

    def choose(self, told, actions):
        at = int(time.time() * 1000)
        body = {"op": "approval_waits", "node": told["device"], "key": self.fingerprint, "actions": sorted(actions), "at_ms": at}
        return {"op": "choose", "public": self.public, "actions": sorted(actions), "at_ms": at, "sig": self.sign("approval-waits", body)}

    def decide(self, request, decision, code):
        body = {**request["challenge"], "decision": decision, "key": self.fingerprint}
        return {"op": "decide", "id": request["id"], "decision": decision, "pick": code, "signer": self.fingerprint,
                "sig": self.sign("approval", body)}


def test_a_chosen_action_waits_for_the_phone_and_only_its_answer_lets_it_happen(pooled, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CLAUDECODE", "1")
    nodes = pooled
    given, other = a_run(tmp_path, "given"), a_run(tmp_path, "lab")
    client = agent_devices.client_of(nodes.a.state)
    held = sessions.register(client, given.board, sessions.Native("", "claude-code", "plumbing-asker"))
    agent = sessions.Session(client, given.board, held.token, held.name)
    phone = agent_devices.Asking(service_pool.Pool(nodes.b.state), nodes.idb)
    host, key, listed = nodes.fingerprint(nodes.a), PhoneKey(), tmp_path / "waiting.json"

    with pytest.raises(agent_devices.Refused) as no:   # a phone this computer gave no project answers nothing for it
        phone.ask(host, {"op": "approvals"})
    assert no.value.status == 403
    give(nodes, given.board)
    told = phone.ask(host, {"op": "approvals"})
    assert (told["actions"], told["approver"], told["approvals"]) == ([], None, [])
    with pytest.raises(agent_devices.Refused, match="This is my device"):   # a guest's device is given a project too
        phone.ask(host, key.choose(told, ["link_write"]))
    person.on(client, place.DEVICE).call("device_trust", device=nodes.fingerprint(nodes.b), trusted=True)
    told = phone.ask(host, key.choose(told, ["link_write"]))
    assert told["actions"] == ["link_write"] and told["approver"]["key"] == key.fingerprint

    def link():
        agent.call("link", to=other.board, channels=[], mode="rw")

    with pytest.raises(NodeError, match="waits for the person's approval"):
        link()
    denied = autoapprove.request(agent, [Ask("link_write", f"{given.board}>{other.board}")])
    assert denied.state == "pending" and denied.code and denied.code in denied.message(), denied
    [seen] = phone_approvals.turn(phone, listed)
    assert seen == {"id": denied.id, "title": denied.title, "computer": seen["computer"]} and json.loads(listed.read_text()) == [seen]
    [request] = phone.ask(host, {"op": "approvals"})["approvals"]
    assert f"Let the board {other.board} read and write into the board {given.board}," in request["text"], request["text"]
    with pytest.raises(agent_devices.Refused, match=r"waits for the phone|not one of your keys"):
        phone.ask(host, PhoneKey().decide(request, "approve", denied.code))
    phone.ask(host, key.decide(request, "deny", denied.code))
    assert agent.call("approval_status", id=denied.id)["state"] == "denied"
    assert phone_approvals.turn(phone, listed) == [] and json.loads(listed.read_text()) == []
    with pytest.raises(NodeError, match="waits for the person's approval"):
        link()

    again = autoapprove.request(agent, [Ask("link_write", f"{given.board}>{other.board}")])
    [request] = phone.ask(host, {"op": "approvals"})["approvals"]
    phone.ask(host, key.decide(request, "approve_repeat", again.code))
    assert agent.call("approval_status", id=again.id)["state"] == "approved"
    link()
