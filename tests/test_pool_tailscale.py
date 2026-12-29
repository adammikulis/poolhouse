"""The founder's Tailscale client: kept under the keystore, sent only to the API, used to make one-off tagged keys.

The API here is a stand-in on loopback that answers as Tailscale's endpoints do; no account and nothing off this machine.
"""
from __future__ import annotations

import json
import re
import runpy
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse import credentials, errors, pool_tailscale
from poolhouse.api import pool

SECRET = "tskey-client-stand-in-secret"


DEFAULT = {"grants": [{"src": ["*"], "dst": ["*"], "ip": ["*"]}]}
CLOSED = {"grants": [{"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]},
                     {"src": ["tag:poolhouse"], "dst": ["tag:poolhouse"], "ip": ["tcp:7447"]}]}
DEVICES = [{"id": "1", "tags": ["tag:poolhouse"], "addresses": ["100.64.0.9"]},
           {"id": "2", "addresses": ["100.64.0.9"]},
           {"id": "3", "tags": ["tag:poolhouse"], "addresses": ["100.64.0.3"]}]


@pytest.fixture
def api():
    asked: list[tuple[str, str, bytes]] = []
    policy = dict(CLOSED)

    class Stand(BaseHTTPRequestHandler):
        def answer(self, status, answer):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def do_GET(self):
            asked.append((f"GET {self.path}", self.headers.get("Authorization", ""), b""))
            self.answer(200, policy if self.path.endswith("/acl") else {"devices": DEVICES})

        def do_DELETE(self):
            asked.append((f"DELETE {self.path}", self.headers.get("Authorization", ""), b""))
            self.answer(200, {})

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            asked.append((self.path, self.headers.get("Authorization", ""), body))
            form = dict(urllib.parse.parse_qsl(body.decode()))
            if self.path == "/api/v2/oauth/token" and form.get("client_secret") != SECRET:
                self.answer(401, {"message": f"bad secret {form.get('client_secret')}"})
            elif self.path == "/api/v2/oauth/token":
                self.answer(200, {"access_token": "access-1"})
            else:
                self.answer(200, {"key": "tskey-auth-one-off"})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked, policy
    server.shutdown()
    server.server_close()


def test_the_client_is_kept_under_the_keystore_and_makes_one_off_tagged_keys(api):
    url, asked, _ = api
    pool_tailscale.save("id-1", SECRET, port=7447, api=url)
    assert pool_tailscale.mint(7447) == "tskey-auth-one-off"
    on_disk = [p for p in credentials.wrapped_path().parent.rglob("*") if p.is_file()]
    assert credentials.wrapped_path() in on_disk
    assert not any(SECRET.encode() in p.read_bytes() for p in on_disk), "the secret is never in the clear"
    path, authorization, body = asked[-1]
    assert (path, authorization) == ("/api/v2/tailnet/-/keys", "Bearer access-1")
    made = json.loads(body)["capabilities"]["devices"]["create"]
    assert made == {"reusable": False, "ephemeral": False, "preauthorized": True, "tags": ["tag:poolhouse"]}
    pool_tailscale.forget()
    assert not pool_tailscale.configured()


def test_a_wrong_secret_is_refused_without_repeating_it_and_is_not_kept(api):
    with pytest.raises(errors.Error) as refused:
        pool_tailscale.save("id-1", "tskey-client-wrong", port=7447, api=api[0])
    assert "refused this client" in str(refused.value) and "wrong" not in str(refused.value)
    assert not pool_tailscale.configured()


def test_no_key_is_made_while_the_policy_lets_a_tagged_device_reach_more(api):
    url, asked, policy = api
    policy.clear()
    policy.update(DEFAULT)
    with pytest.raises(errors.Error, match="source \\*"):
        pool_tailscale.save("id-1", SECRET, port=7447, api=url)
    assert not any(path.endswith("/keys") for path, _, _ in asked) and not pool_tailscale.configured()


@pytest.mark.parametrize("policy", [
    {}, {"ssh": []}, DEFAULT,
    {"acls": [{"action": "accept", "src": ["*"], "dst": ["*:*"]}]},
    {"grants": [*CLOSED["grants"], {"src": ["tag:poolhouse"], "dst": ["tag:poolhouse"], "ip": ["*"]}]},
    {"grants": [{"src": ["autogroup:tagged"], "dst": ["tag:server"], "ip": ["tcp:22"]}]},
    {"grants": [{"src": ["100.64.0.0/10"], "dst": ["*"], "ip": ["*"]}]},
    {"grants": CLOSED["grants"], "ssh": [{"action": "accept", "src": ["*"], "dst": ["tag:server"]}]},
    # Tailscale reads keys and names whatever their case
    {"Grants": [{"Src": ["*"], "Dst": ["*"], "IP": ["*"]}]},
    {"grants": CLOSED["grants"], "ACLs": [{"Action": "accept", "Src": ["*"], "Dst": ["*:*"]}]},
    {"grants": [{"src": ["TAG:PoolHouse"], "dst": ["*"], "ip": ["*"]}]},
    {"grants": CLOSED["grants"], "Grants": []},
    # what is not understood is refused
    {"grants": [{"dst": ["*"], "ip": ["*"]}]},
    {"grants": [{"src": [], "dst": ["*"], "ip": ["*"]}]},
    {"grants": [{"src": ["autogroup:member"], "dst": ["*"]}]},
    {"grants": [{"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"], "sources": ["*"]}]},
    {"grants": [{"src": ["tag:poolhouse"], "dst": ["tag:poolhouse"], "app": {"example.com/cap/x": [{}]}}]},
    {"grants": None}, {"acls": [{"action": "allow", "src": ["a@b.example"], "dst": ["*:*"]}]},
    {"grants": CLOSED["grants"], "services": {}},
    {"grants": CLOSED["grants"], "nodeAttrs": [{"target": ["*"], "attr": ["funnel"]}]},
    {"grants": CLOSED["grants"], "autoApprovers": {"exitNode": ["tag:poolhouse"]}}])
def test_a_policy_that_reaches_further_is_named_as_open(policy):
    assert pool_tailscale.open_policy(policy, {7447})


@pytest.mark.parametrize("policy", [
    CLOSED, {"grants": []},
    {"Grants": [{"Src": ["Autogroup:Member"], "Dst": ["*"], "IP": ["*"]}], "tagOwners": {"tag:poolhouse": ["autogroup:admin"]},
     "ssh": [{"action": "check", "src": ["autogroup:member"], "dst": ["autogroup:self"], "users": ["autogroup:nonroot"]}],
     "nodeAttrs": [{"target": ["autogroup:member"], "attr": ["funnel"]}]},
    {"acls": [{"action": "accept", "src": ["autogroup:member", "group:dev"], "dst": ["*:*"]},
              {"action": "accept", "src": ["tag:poolhouse"], "dst": ["tag:poolhouse:7447"]}]}])
def test_a_policy_closed_to_tagged_devices_is_accepted(policy):
    assert pool_tailscale.open_policy(policy, {7447}) == ""


def test_only_the_pool_s_own_devices_at_the_given_addresses_are_deleted(api):
    url, asked, _ = api
    pool_tailscale.save("id-1", SECRET, port=7447, api=url)
    pool_tailscale.remove_devices({"100.64.0.9"})
    assert [path for path, _, _ in asked if path.startswith("DELETE")] == ["DELETE /api/v2/device/1"]


def test_the_founder_gives_an_admitted_device_its_key_and_deletes_a_departed_one(api, monkeypatch):
    """The app's standing work against what the node says: the node's answers are written out here, the API is the stand-in."""
    url, asked, _ = api
    pool_tailscale.save("id-1", SECRET, port=7447, api=url)
    said = {"fingerprint": "me", "listen": "0.0.0.0:7447", "members": [{"fingerprint": "me", "status": "active", "by": "found"}],
            "tailnet_wanted": ["joiner"], "tailnet_gone": ["100.64.0.9"]}
    given: list[dict] = []
    monkeypatch.setattr(pool._node, "person_session", lambda: SimpleNamespace(token="t"))
    monkeypatch.setattr(pool._node, "call", lambda method, params=None, token="": given.append(params) or {} if method == "tail_give" else said)
    done: set[str] = set()
    pool.tend_tailscale(done)
    assert given == [{"fingerprint": "joiner", "key": "tskey-auth-one-off"}] and done == {"100.64.0.9"}
    assert any(path == "DELETE /api/v2/device/1" for path, _, _ in asked)
    said["members"][0]["status"] = "left"
    pool.tend_tailscale(done)
    assert not pool_tailscale.configured(), "a device out of its pool keeps no client"


def test_only_the_founder_s_device_sets_tailscale_up(monkeypatch):
    """The app forgets the client on any other device of the pool (`tend_tailscale`), so none is taken there."""
    joined = SimpleNamespace(governance="governed", members=(SimpleNamespace(this_device=True, joined_by="code"),
                                                            SimpleNamespace(this_device=False, joined_by="found")))
    monkeypatch.setattr(pool.caller, "marked", lambda: False)
    monkeypatch.setattr(pool._node, "person_session", lambda: SimpleNamespace(token="t"))
    monkeypatch.setattr(pool, "status", lambda: joined)
    with pytest.raises(errors.Error, match="founded this pool"):
        pool.set_up_tailscale("id-1", SECRET)
    assert not pool_tailscale.configured()


LIBRARY = {"win32": "poolhousetail.dll", "darwin": "libpoolhousetail.dylib"}.get(sys.platform, "libpoolhousetail.so")


NOTICES = "the licence texts of this release"


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    """This process as a packaged app runs: frozen, unpacked into a folder that holds what the app carries, and no building."""
    unpacked = tmp_path / "unpacked"
    (unpacked / "tailnet").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(unpacked), raising=False)
    monkeypatch.setattr(pool_tailscale.subprocess, "run", lambda *args, **kwargs: pytest.fail(f"a packaged app built something: {args}"))
    return unpacked / "tailnet"


def carries(bundle, library: bytes) -> None:
    (bundle / LIBRARY).write_bytes(library)
    (bundle / "NOTICES.txt").write_text(NOTICES, encoding="utf-8")


def test_a_packaged_app_uses_the_library_it_carries_and_an_upgrades_replaces_it(bundle, tmp_path):
    state = tmp_path / "state"
    carries(bundle, b"the library of this release")
    pool_tailscale.ensure_library(state)
    assert (state / "tailnet" / LIBRARY).read_bytes() == b"the library of this release"
    assert (state / "tailnet" / "NOTICES.txt").read_text(encoding="utf-8") == NOTICES
    carries(bundle, b"the library of the next release")
    pool_tailscale.ensure_library(state)
    assert (state / "tailnet" / LIBRARY).read_bytes() == b"the library of the next release"


def test_a_packaged_app_without_the_library_says_so_and_builds_nothing(bundle, tmp_path):
    with pytest.raises(errors.Error, match="carries no Tailscale library: install it again"):
        pool_tailscale.ensure_library(tmp_path / "state")


@pytest.mark.parametrize("carried", [None, b"not a library"])
def test_the_check_of_a_packaged_app_fails_when_the_library_is_absent_or_does_not_load(carried, bundle):
    if carried:
        carries(bundle, carried)
    done = runpy_the_module()
    assert done.startswith("tailnet: ") and ("install it again" in done if carried is None else LIBRARY in done), done


def runpy_the_module() -> str:
    """`poolhouse-headless -m poolhouse.pool_tailscale` as the frozen entry point runs it; what it exits with."""
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("poolhouse.pool_tailscale", run_name="__main__")
    return str(ended.value.code)


def test_the_check_asks_the_library_for_every_function_the_node_loads():
    loader = (Path(__file__).resolve().parents[1] / "app" / "poolhouse-node" / "src" / "tail.rs").read_text(encoding="utf-8")
    assert set(pool_tailscale.LOADED) == set(re.findall(r'symbol!\(b"ph_tail_(\w+)\\0"\)', loader))
