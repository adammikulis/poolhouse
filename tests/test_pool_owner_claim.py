from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from poolhouse.api import pool


@pytest.mark.parametrize("mode", ["anchored", "unanchored"])
def test_claim_signs_the_exact_node_draft_with_the_person_key(monkeypatch, mode):
    key = SimpleNamespace(public=b"a" * 32, sign_bytes=Mock(side_effect=[b"d" * 64, b"b" * 64, b"c" * 64] if mode == "unanchored" else [b"b" * 64, b"c" * 64]))
    def call(method, *args, **kwargs):
        if method == "pool_status":
            return {"pool": "pool-id", "governance": {"charter_hash": "aa"}}
        if method == "owner_provision":
            assert kwargs["proof"] == (b"d" * 64).hex()
            return {"public": key.public.hex()}
        if method.endswith("draft"):
            return {"entry": {"key": key.public.hex()}, "acceptance_bytes": "01"}
        if method.endswith("act"):
            assert kwargs["entry"]["acceptance"] == (b"b" * 64).hex()
            return {"act": {"kind": "owner_enroll"}, "sign_bytes": "02"}
        assert kwargs["act"]["signatures"] == [{"kind": "admin", "key": key.public.hex(), "sig": (b"c" * 64).hex()}]
        return {"ok": True}
    client = SimpleNamespace(call=Mock(side_effect=call), state=None)
    session = SimpleNamespace(client=client, token="person-token")
    monkeypatch.setattr(pool._node, "person_session", lambda: session)
    monkeypatch.setattr(pool.person_key, "enrolled", lambda *_: key)
    monkeypatch.setattr(pool.computer_key, "PoolKeys", lambda *_: SimpleNamespace(owner=lambda _: key))
    monkeypatch.setattr(pool, "status", lambda: SimpleNamespace(owner_claim=mode))
    pool.claim_owner()
    assert [c.args for c in key.sign_bytes.call_args_list[-2:]] == [(b"\x01",), (b"\x02",)]
    assert all(c.args[2] == "person-token" for c in client.call.call_args_list if c.args[0] != "pool_status")


def test_claim_requires_person_session(monkeypatch):
    monkeypatch.setattr(pool._node, "person_session", lambda: None)
    with pytest.raises(pool.Refusal):
        pool.claim_owner()


def test_owner_claim_route_requires_a_signed_in_window(tmp_path, monkeypatch):
    from tests.kit.daemon import Serving
    serving = Serving(tmp_path)
    try:
        monkeypatch.setattr(serving.ui.pool_actions, "claim_owner", Mock(return_value={"claimed": True}))
        status, _, _ = serving.call("/ui/pool/claim-owner", method="POST", body={})
        assert status == 403
        cookie = serving.ticket_session()[2]["Set-Cookie"].split(";")[0]
        status, body, _ = serving.call("/ui/pool/claim-owner", method="POST", body={}, cookie=cookie)
        assert status == 200 and body["claimed"]
        serving.ui.pool_actions.claim_owner.assert_called_once_with()
    finally:
        serving.close()


pytest_plugins = ["node_kit"]


@pytest.mark.parametrize("mode", ["anchored", "unanchored", "a lone phone key"])
def test_claim_uses_real_node_and_enrolled_key(workspace_node, monkeypatch, mode):
    from node_kit import enrol_as_computer_key, enrol_as_phone_key

    from poolhouse.board import founding, session as board_session
    from poolhouse.fleet.onboard.manifest import Signer
    node = workspace_node
    key = Signer.generate()
    if mode == "anchored":
        enrol_as_computer_key(node, key)
    elif mode == "a lone phone key":
        enrol_as_phone_key(node, key)
    made = board_session.register(node.client, "pool", board_session.Native("model", "codex", "founder"), "")
    node.client.call("pool_create", "", made.token, title="home", policy="secure", project="")
    person = founding.pool_session(node.client, person_session=True)
    monkeypatch.setattr(pool._node, "person_session", lambda: person)
    monkeypatch.setattr(pool.person_key, "enrolled", lambda *_: key)
    owner_claim = node.client.call("pool_status")["governance"]["owner_claim"]
    assert owner_claim == ("anchored" if mode == "anchored" else "unanchored"), "a phone's key is not committed: no shipped path has it sign the owner's enrolment"
    if mode != "anchored":
        from test_computer_key import MemoryKeystore
        monkeypatch.setattr(pool.computer_key.keystore, "default", lambda: MemoryKeystore())
    monkeypatch.setattr(pool, "status", lambda: SimpleNamespace(owner_claim=node.client.call("pool_status")["governance"]["owner_claim"]))
    result = pool.claim_owner()
    assert result
    with pytest.raises(pool.Refusal):
        pool.claim_owner()


def test_owner_key_is_reused_after_retry_and_concurrent_creation(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from test_computer_key import MemoryKeystore

    from poolhouse.board.computer_key import PoolKeys
    ks = MemoryKeystore()
    def create():
        return PoolKeys(tmp_path, None, "", ks=ks).owner("pool-id").public
    with ThreadPoolExecutor(max_workers=2) as threads:
        keys = list(threads.map(lambda _: create(), range(2)))
    assert keys[0] == keys[1] == create()


def test_missing_keystore_returns_a_refusal(monkeypatch):
    from poolhouse.fleet.onboard.signing import KeyStoreError
    session = SimpleNamespace(client=SimpleNamespace(state=None, call=lambda *_: {"pool":"pool", "governance":{"charter_hash":"abc"}}), token="person")
    monkeypatch.setattr(pool._node, "person_session", lambda: session)
    monkeypatch.setattr(pool, "status", lambda: SimpleNamespace(owner_claim="unanchored"))
    def unavailable(_):
        raise KeyStoreError("OS keystore unavailable")
    monkeypatch.setattr(pool.computer_key, "PoolKeys", lambda *_: SimpleNamespace(owner=unavailable))
    with pytest.raises(pool.Refusal, match="keystore unavailable"):
        pool.claim_owner()
