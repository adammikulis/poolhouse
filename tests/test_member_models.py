"""A model one device of a pool serves, used from another, between two real nodes: the launch and the chat of the first device on the model the
second holds, the lease the second's broker keeps while they run, and what ends it.

PLUMBING ONLY: the model server the serving daemon starts is the canned protocol server (it marks every reply
`[CANNED RESPONSE, NOT A MODEL]`); no model runs.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import shutil
import socket
import ssl
import threading
import time
import urllib.parse
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from remote_client_support import RemoteClientServer
from service_kit import node_binary, two_nodes  # noqa: F401  (fixtures)

from poolhouse import chat, claude, harnessid, pool_cli, serverkeys
from poolhouse.board.service_binding import Keeper
from poolhouse.fleet import roster, service_pool, tls
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.serving import Hosting, ServeSettings, Serving
from poolhouse.http import Options, ServerError, open_stream, request_json
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import LlamaServerBackend, ServerManager
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import CANNED_MARKER, canned_binary
from tests.kit.gguf import write_gguf

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")

NAME = "qwen3-4b.gguf"


def until(predicate, seconds=30.0):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.05)
    return predicate()


@dataclass
class Shared:
    """One device serving ``NAME``, and the other device of the pool, which uses it."""

    nodes: object
    manager: ServerManager
    hosting: Hosting
    server: RemoteClientServer
    device: str
    port: int
    consumer: dict

    def holders(self):
        """Who holds the model server in the broker of the serving device."""
        return [holder for row in self.manager.broker.snapshot()["servers"] if row["port"] == self.port for holder in row["holders"]]


@contextlib.contextmanager
def serving(nodes, tmp_path, index):
    """The daemon of device ``index`` serving a model it holds, both devices bound as compute services of the pool."""
    root = tmp_path / "serving-daemon"
    (root / "models").mkdir(parents=True)
    model = write_gguf(root / "models" / NAME, {"general.architecture": "llama", "llama.context_length": 8192})
    with model.open("r+b") as out:
        out.truncate(2 << 20)
    manager = ServerManager(LlamaServerBackend(binary=canned_binary(tmp_path)), state_file=lease_file())
    shown = Serving(root / "serving.json")
    hosting = Hosting(root, shown, manager=manager)
    server = None
    try:
        port = hosting.start(model, ServeSettings(context=4096)).port
        identity, pool = nodes.ids[index], service_pool.Pool(nodes.devices[index].state)
        files = root / "files"
        files.mkdir()
        daemon = Daemon(JobRunner(root, files), files, "owner-token-of-the-serving-device", name=nodes.devices[index].name, members=pool,
                        serving=shown, hosting=hosting, report=lambda: {}, service_identity=lambda: identity)
        server = RemoteClientServer(make_handler(daemon), tls=tls.member_context(identity, pool))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for number, (device, held) in enumerate(zip(nodes.devices, nodes.ids, strict=True)):
            endpoint = f"https://127.0.0.1:{server.server_port if number == index else 9}"
            assert Keeper(device.state, lambda held=held: held, lambda endpoint=endpoint: endpoint).check() is True
        nodes.settle()
        [name] = [row.name for row in service_pool.Pool(nodes.a.state).services() if row.fingerprint == identity.fingerprint]
        other = 1 - index
        consumer = {"pool": service_pool.Pool(nodes.devices[other].state), "identity": nodes.ids[other]}
        yield Shared(nodes, manager, hosting, server, name, port, consumer)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        hosting.close()
        manager.broker.stop_all()


@pytest.fixture
def served(two_nodes, tmp_path):  # noqa: F811
    """The second device serves; this process is the first device and uses it."""
    with serving(two_nodes, tmp_path, 1) as shared:
        yield shared


def asked(base_url, **over):
    """One chat question to the server at ``base_url``, as a program on this computer asks it; the text that came back."""
    got = request_json(f"{base_url}/v1/chat/completions", payload={"model": "any", "messages": [{"role": "user", "content": "hi"}]},
                       options=Options(timeout=30, **over))
    return got["choices"][0]["message"]["content"]


def answered(base_url, method, path, key=None, body=None):
    """The status and body of one raw request to the listener at ``base_url``, with ``key`` or none."""
    address = urllib.parse.urlsplit(base_url)
    conn = http.client.HTTPConnection(address.hostname, address.port, timeout=30)
    try:
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        conn.request(method, path, body=body, headers={**headers, **({"Content-Type": "application/json"} if body else {})})
        got = conn.getresponse()
        return got.status, got.read().decode()
    finally:
        conn.close()


def test_a_model_another_device_serves_is_used_from_here_and_held_there_while_it_is(served):
    from poolhouse import member_model
    from poolhouse.fleet.member_leases import Refused

    before, said = served.holders(), []
    with member_model.used(served.device, say=said.append) as taken:
        assert (taken.model, taken.device) == (NAME, served.device)
        assert urllib.parse.urlsplit(taken.base_url).hostname == "127.0.0.1"
        assert asked(taken.base_url).startswith(CANNED_MARKER)
        with open_stream(f"{taken.base_url}/v1/chat/completions", method="POST", options=Options(timeout=30),
                         data=json.dumps({"model": "any", "stream": True, "messages": [{"role": "user", "content": "hi"}]}).encode()) as stream:
            streamed = stream.read().decode()
        assert "data:" in streamed and CANNED_MARKER in streamed
        [held] = [one for one in served.holders() if one not in before]
        assert "member" in held["reason"]
        [lease] = served.hosting.member_leases.listed("")
        assert (lease["model"], lease["port"]) == (NAME, served.port)
        with pytest.raises(Refused):
            served.hosting.member_leases.end("f" * 64, lease["lease"])
    assert served.holders() == before and served.hosting.member_leases.listed("") == []
    assert served.port in recorded_servers(lease_file()), "the server the device serves itself is left up"
    address = urllib.parse.urlsplit(taken.base_url)
    with pytest.raises(OSError):
        http.client.HTTPConnection(address.hostname, address.port, timeout=2).request("GET", "/v1/models")


@pytest.mark.redteam
def test_the_listener_here_answers_only_its_key_and_only_the_paths_a_model_is_asked_on(served):
    from poolhouse import member_model

    with member_model.used(served.device, say=lambda _line: None) as taken:
        key = serverkeys.for_url(taken.base_url)
        assert key and answered(taken.base_url, "GET", "/v1/models", key)[0] == 200
        assert answered(taken.base_url, "GET", "/v1/models")[0] == 401
        assert answered(taken.base_url, "GET", "/v1/models", "not-the-key")[0] == 401
        for method, path in (("POST", "/v1/load"), ("POST", "/slots/0?action=erase"), ("GET", "/jobs"), ("POST", "/leases")):
            status, body = answered(taken.base_url, method, path, key, "{}" if method == "POST" else None)
            assert status == 404 and CANNED_MARKER not in body, (method, path, body)
        for path in ("http://example.invalid/v1/models", "//example.invalid/v1/models", "/v1/models/../../jobs", "/v1%2fload"):
            status, body = answered(taken.base_url, "GET", path, key)
            assert status == 400 and CANNED_MARKER not in body, (path, body)
        assert answered(taken.base_url, "GET", "/v1/models?poolhouse_model=another", key)[0] == 200, "the program chooses no other model"


def test_a_stream_cut_off_on_the_way_says_so_instead_of_ending_as_if_whole():
    """PLUMBING ONLY: the answer that is cut off is bytes this test writes, no model runs."""
    from poolhouse import member_model

    far, near = socket.socketpair()
    here, program = socket.socketpair()
    with near, here, program:
        with far:
            far.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n"
                        b"d\r\ndata: first\n\n\r\nff\r\ndata: cut")
        answer = http.client.HTTPResponse(near)
        answer.begin()
        member_model._Listener(SimpleNamespace(device="studio"))._relay(here, "POST", answer)
        here.shutdown(socket.SHUT_WR)
        got = program.makefile("rb").read().decode()
    assert got.startswith("HTTP/1.1 200 ") and "data: first" in got
    said = got.rsplit("event: error\ndata: ", 1)
    assert len(said) == 2 and "studio stopped answering part way" in json.loads(said[1])["error"]["message"]


def test_a_device_put_out_of_the_pool_is_refused_and_its_lease_is_let_go(two_nodes, tmp_path):  # noqa: F811
    from poolhouse import member_model

    with serving(two_nodes, tmp_path, 0) as shared:
        shared.hosting.member_leases.reap_s = 0.2
        before, said = shared.holders(), []
        with member_model.used(shared.device, say=said.append, **shared.consumer) as taken:
            assert asked(taken.base_url).startswith(CANNED_MARKER) and len(shared.holders()) == len(before) + 1
            key = serverkeys.for_url(taken.base_url)
            shared.nodes.a.person.remove_member(shared.nodes.a, shared.nodes.fingerprint(shared.nodes.b))
            assert until(lambda: shared.holders() == before and shared.hosting.member_leases.listed("") == [])
            status, body = answered(taken.base_url, "POST", "/v1/chat/completions", key, "{}")
            assert status >= 400 and CANNED_MARKER not in body
        with pytest.raises(member_model.Unavailable), member_model.used(shared.device, say=said.append, **shared.consumer):
            pytest.fail("a removed device was given a model")
        assert shared.holders() == before


def test_a_device_that_stops_answering_ends_the_use_with_the_reason(served):
    from poolhouse import member_model

    served.hosting.member_leases.ttl_s = 2.0
    said = []
    with member_model.used(served.device, say=said.append) as taken:
        key = serverkeys.for_url(taken.base_url)
        served.server.shutdown()
        served.server.server_close()
        status, body = answered(taken.base_url, "GET", "/v1/models", key)
        assert status == 502 and served.device in body
        assert until(lambda: any("lost" in line and served.device in line for line in said))
        status, body = answered(taken.base_url, "GET", "/v1/models", key)
        assert status == 503 and "lost" in body


def test_a_model_server_stopped_on_its_device_ends_the_use_with_the_reason(served):
    from poolhouse import member_model

    served.hosting.member_leases.ttl_s = 2.0
    said = []
    with member_model.used(served.device, say=said.append) as taken:
        kill_process_tree(recorded_servers(lease_file())[served.port]["pid"])
        assert until(lambda: any(served.device in line and "stopped" in line for line in said)), said
        status, body = answered(taken.base_url, "GET", "/v1/models", serverkeys.for_url(taken.base_url))
        assert status == 503 and "stopped" in body


@pytest.mark.redteam
def test_the_lease_routes_give_a_stranger_nothing_and_a_member_only_its_own(two_nodes, tmp_path, monkeypatch):  # noqa: F811
    from poolhouse.fleet.remote import Member, MemberError

    with serving(two_nodes, tmp_path, 0) as shared:
        leases = shared.hosting.member_leases
        owners = leases.open("", "this device", NAME, lambda: None)["lease"]
        before = shared.holders()
        [row] = [one for one in shared.consumer["pool"].services() if one.name == shared.device]
        member = Member.from_binding(row, **shared.consumer)

        def status(path, data=b"{}", method="POST"):
            with pytest.raises(MemberError) as refused:
                member._request(method, path, data=data, options=Options(headers={"Content-Type": "application/json"}, timeout=30))
            return refused.value.status

        assert json.loads(member._request("GET", "/leases")[1]) == {"leases": []}
        assert status(f"/leases/{owners}/renew") == 404 and status(f"/leases/{owners}/end") == 404
        assert status(f"/leases/{owners}/delete") == 404 and status("/leases/../jobs") == 404
        assert [status("/leases", body) for body in (b"not json", b"[]", b"{}", b'{"model": ["a"]}')] == [400, 400, 400, 400]
        assert status("/leases", b'{"model": "../../../../etc/passwd"}') == 404
        monkeypatch.setattr("poolhouse.fleet.member_leases.MOST_PER_MEMBER", 1)
        one = member.lease_model(NAME)["lease"]
        assert status("/leases", json.dumps({"model": NAME}).encode()) == 429
        member.end_lease(one)
        stranger = http.client.HTTPSConnection("127.0.0.1", shared.server.server_port, context=ssl._create_unverified_context(), timeout=30)
        with contextlib.closing(stranger):
            stranger.request("POST", "/leases", body=json.dumps({"model": NAME}), headers={"Content-Type": "application/json"})
            assert stranger.getresponse().status in (401, 403)
        assert shared.holders() == before and [one["lease"] for one in leases.listed("")] == [owners]
        leases.end("", owners)


def test_a_lease_gone_over_there_is_taken_again_while_the_model_is_still_served(served):
    from poolhouse import member_model

    served.hosting.member_leases.ttl_s = 2.0
    said = []

    def leased():
        return [one["lease"] for one in served.hosting.member_leases.listed("")]

    with member_model.used(served.device, say=said.append):
        [first] = leased()
        served.hosting.member_leases.end("", first)
        assert until(lambda: len(leased()) == 1 and leased() != [first]) and said == []
    assert leased() == []


def test_a_lease_nobody_renews_is_let_go(served):
    from poolhouse.fleet.remote import Member

    served.hosting.member_leases.ttl_s, served.hosting.member_leases.reap_s = 0.5, 0.1
    before = served.holders()
    [row] = [one for one in service_pool.Pool(served.nodes.a.state).services() if one.name == served.device]
    member = Member.from_binding(row)
    opened = member.lease_model(NAME)
    assert len(served.holders()) == len(before) + 1 and opened["ttl_s"] == 0.5
    assert until(lambda: served.holders() == before)
    with pytest.raises(ServerError, match="not renewed"):
        member.renew_lease(opened["lease"])


def session_of(made, *_):
    return harnessid.HarnessSession(made)


def test_a_launcher_runs_on_a_model_another_device_serves(served, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    before, said, seen = served.holders(), [], []

    def run(made):
        url, key = made.env["ANTHROPIC_BASE_URL"], made.env["ANTHROPIC_AUTH_TOKEN"]
        seen.append((url, len(served.holders()) - len(before), asked(url, headers={"Authorization": f"Bearer {key}"})))
        return 0

    def launched(*words):
        return claude.launch([*words, "--project", str(project), "--claude", shutil.which("true") or "true"], say=said.append,
                             session_factory=session_of, run_claude=run)

    assert launched("--on", served.device) == 0, said
    [(url, held, reply)] = seen
    assert urllib.parse.urlsplit(url).hostname == "127.0.0.1" and held == 1 and reply.startswith(CANNED_MARKER)
    assert served.holders() == before
    assert launched("--on", served.device, "no-such-model") == 2 and NAME in said[-1], said
    assert launched("--on", "no-such-device") == 2 and "no-such-device" in said[-1] and served.device in said[-1], said
    assert len(seen) == 1 and served.holders() == before


def test_a_chat_runs_on_a_model_another_device_serves(served):
    before, out = served.holders(), io.StringIO()
    args = chat.COMMAND.parser().parse_args(["--on", served.device])
    assert chat.serve(args, io.StringIO("hi\n"), out) == 0, out.getvalue()
    assert CANNED_MARKER in out.getvalue(), out.getvalue()
    assert served.holders() == before
    unknown = io.StringIO()
    assert chat.serve(chat.COMMAND.parser().parse_args(["--on", "no-such-device"]), io.StringIO(""), unknown) == 1
    assert "no-such-device" in unknown.getvalue()


def test_pool_status_says_which_device_serves_what(served, monkeypatch):
    monkeypatch.setattr(roster, "already_running", lambda _port: None)   # this computer's own daemon is no part of this pool
    lines = []
    monkeypatch.setattr(pool_cli, "say", lines.append)
    assert pool_cli.main(["status", "--json"]) == 0, lines
    [row] = json.loads(lines[-1])["serving"]
    assert (row["device"], row["self"]) == (served.device, False) and f"{NAME}:{served.port}" in row["models"]
