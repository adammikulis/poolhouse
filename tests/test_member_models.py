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
import os
import shutil
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from remote_client_support import RemoteClientServer
from service_kit import Nodes, node_binary, two_nodes  # noqa: F401  (fixtures)
from testfarm_kit import devices, enter, join, skip_unless_possible

from poolhouse import chat, claude, harnessid, macauth, node_health, pool_cli, procscan, serverkeys
from poolhouse.board.service_binding import Keeper
from poolhouse.fleet import roster, service_pool, tls
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.infer_proxy import InferProxy
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.serving import Hosting, ServeSettings, Serving
from poolhouse.http import Options, Server, ServerError, open_stream, request_json
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import LlamaServerBackend, ServerManager
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import CANNED_MARKER, canned_binary
from tests.kit.gguf import write_gguf

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases")

NAME = "qwen3-4b.gguf"
NOTICE = "Your prompts and files go to {}, and its replies decide what this session does."
OWNER = macauth.PREFIX + "owner-token-of-the-serving-device"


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
def serving(nodes, tmp_path, index, *, bound=True):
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
        daemon = Daemon(JobRunner(root, files), files, OWNER, name=nodes.devices[index].name, members=pool,
                        serving=shown, hosting=hosting, report=lambda: {}, service_identity=lambda: identity)
        server = RemoteClientServer(make_handler(daemon), tls=tls.member_context(identity, pool))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for number, (device, held) in enumerate(zip(nodes.devices, nodes.ids, strict=True)):
            if number != index and not bound:
                continue
            endpoint = f"https://127.0.0.1:{server.server_port if number == index else 9}"
            assert Keeper(device.state, lambda held=held: held, lambda endpoint=endpoint: endpoint).check() is True
        if bound:
            nodes.settle()
        else:   # the test binds this device itself: only the serving device's service is waited for here
            def listed():
                nodes.a.call("sync_now", token=nodes.a.token)
                return any(row.fingerprint == identity.fingerprint for row in service_pool.Pool(nodes.a.state).services())

            assert until(listed)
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
        assert status("/leases/end") == 403 and [one["lease"] for one in leases.listed("")] == [owners]
        assert status(f"/leases/{owners}/renew") == 404 and status(f"/leases/{owners}/end") == 404
        assert status(f"/leases/{owners}/delete") == 404 and status("/leases/../jobs") == 404
        assert [status("/leases", body) for body in (b"not json", b"[]", b"{}", b'{"model": ["a"]}')] == [400, 400, 400, 400]
        assert status("/leases", b'{"model": "../../../../etc/passwd"}') == 404
        monkeypatch.setattr("poolhouse.fleet.member_leases.MOST_PER_MEMBER", 1)
        one = member.lease_model(NAME)["lease"]
        assert status("/leases", json.dumps({"model": NAME}).encode()) == 429
        member.end_lease(one)
        stranger = http.client.HTTPSConnection("127.0.0.1", shared.server.server_port, context=tls.certificate_context(row.certificate), timeout=30)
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
        assert until(lambda: len(leased()) == 1 and leased() != [first]) and said == [NOTICE.format(served.device)]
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
    assert NOTICE.format(served.device) in said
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
    assert CANNED_MARKER in out.getvalue() and NOTICE.format(served.device) in out.getvalue(), out.getvalue()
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


@pytest.fixture
def twins(node_binary, tmp_path, monkeypatch):  # noqa: F811
    """Three nodes of one pool; the second and third devices are both called ``studio``. This process is the first."""
    skip_unless_possible()
    with devices(node_binary, "a", "b", "c") as made:
        for device in made[1:]:
            device.name = "studio"
        join(made[0], made[1])
        enter(made[0], made[2])
        ids = [tls.identity(tmp_path / f"service-{one}", one) for one in "abc"]
        monkeypatch.setattr(node_health, "default_state", lambda: made[0].state)
        monkeypatch.setattr(tls, "local", lambda: ids[0])
        yield Nodes(made, ids)


@pytest.mark.redteam
def test_a_use_is_pinned_to_one_device_and_a_name_two_devices_share_is_refused(twins, tmp_path):
    from poolhouse import member_model

    with serving(twins, tmp_path, 1) as shared:
        others = [twins.fingerprint(twins.b), twins.fingerprint(twins.devices[2])]
        with pytest.raises(member_model.Unavailable) as refused, member_model.used("studio", say=lambda _line: None):
            pytest.fail("a name two devices have picked one of them")
        assert all(one in str(refused.value) for one in others), refused.value
        for nobody in ("all", "nobody"):
            with pytest.raises(member_model.Unavailable):
                member_model.find(nobody)
        said = []
        shared.hosting.member_leases.ttl_s = 2.0
        with member_model.used(others[0], say=said.append) as taken:
            assert (taken.fingerprint, taken.device) == (others[0], "studio")
            assert asked(taken.base_url).startswith(CANNED_MARKER)
            shared.hosting.member_leases.end("", shared.hosting.member_leases.listed("")[0]["lease"])   # as a restart of its service would
            assert until(lambda: len(shared.hosting.member_leases.listed("")) == 1) and len(said) == 1, said   # taken again, the same device
            twins.a.person.remove_member(twins.a, others[0])
            assert until(lambda: any("no longer a device of this pool" in line for line in said)), said
            status, body = answered(taken.base_url, "POST", "/v1/chat/completions", serverkeys.for_url(taken.base_url), "{}")
            assert status == 503 and "no longer a device" in body


@pytest.mark.redteam
def test_a_device_removed_in_the_middle_of_an_answer_is_passed_on_no_further(served, monkeypatch):
    """PLUMBING ONLY: the serving daemon's answer is two events this test writes, no model runs."""
    from poolhouse import member_model

    go = threading.Event()

    def two_events(self, *_call):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(b"data: CANNED one\n\n")
        self.wfile.flush()
        assert go.wait(60)
        with contextlib.suppress(OSError):
            self.wfile.write(b"data: CANNED two\n\n")
        return True

    monkeypatch.setattr(InferProxy, "_forward", two_events)
    said = []
    with member_model.used(served.device, say=said.append) as taken:
        with open_stream(f"{taken.base_url}/v1/chat/completions", method="POST", options=Options(timeout=30), data=b"{}") as stream:
            assert stream.readline() == b"data: CANNED one\n"
            served.nodes.a.person.remove_member(served.nodes.a, served.nodes.fingerprint(served.nodes.b))
            go.set()
            rest = stream.read().decode()
        assert "CANNED two" not in rest and "stopped answering part way" in rest, rest
        assert until(lambda: any("no longer a device of this pool" in line for line in said)), said


def test_the_limit_on_one_member_s_leases_holds_for_requests_that_arrive_together(two_nodes, tmp_path, monkeypatch):  # noqa: F811
    from poolhouse.fleet.remote import Member, MemberError

    monkeypatch.setattr("poolhouse.fleet.member_leases.MOST_PER_MEMBER", 2)
    with serving(two_nodes, tmp_path, 0) as shared:
        [row] = [one for one in shared.consumer["pool"].services() if one.name == shared.device]
        member = Member.from_binding(row, **shared.consumer)
        together, got, refused = threading.Barrier(12), [], []

        def ask():
            together.wait()
            try:
                got.append(member.lease_model(NAME)["lease"])
            except MemberError as why:
                refused.append(why.status)

        threads = [threading.Thread(target=ask) for _ in range(12)]
        for one in threads:
            one.start()
        for one in threads:
            one.join(120)
        assert len(shared.hosting.member_leases.listed("")) == 2 and len(got) == 2 and set(refused) == {429}, (len(got), refused)


@pytest.mark.redteam
def test_the_listener_takes_no_key_but_its_own_while_that_key_is_being_recorded(monkeypatch):
    from poolhouse import member_model

    real, go, recording = serverkeys.issue, threading.Event(), threading.Event()

    def slow(*said):
        recording.set()
        assert go.wait(30)
        return real(*said)

    monkeypatch.setattr(serverkeys, "issue", slow)
    listener = member_model._Listener(SimpleNamespace(ended="the use ended", device="studio"))
    starting = threading.Thread(target=listener.start)
    starting.start()
    try:
        assert recording.wait(10)
        with socket.create_connection(("127.0.0.1", listener.port), timeout=10) as conn:
            conn.sendall(b"GET /v1/models HTTP/1.1\r\nHost: x\r\nx-api-key: \r\n\r\n")
            status = conn.recv(200).split(b"\r\n")[0]
    finally:
        go.set()
        starting.join(30)
        listener.stop()
    assert b" 401 " in status, status


class Typed(io.StringIO):
    """What a person types in a chat, noting how many leases the other device holds as each line is read."""

    def __init__(self, text, leases):
        super().__init__(text)
        self.leases, self.held = leases, []

    def readline(self, *limit):
        self.held.append(len(self.leases.listed("")))
        return super().readline(*limit)


def test_a_chat_that_switches_model_lets_go_of_the_one_before(served):
    before, out = served.holders(), io.StringIO()
    typed = Typed(f"/model {NAME}\n/model {NAME}\nhi\n", served.hosting.member_leases)
    args = chat.COMMAND.parser().parse_args(["--on", served.device])
    assert chat.serve(args, typed, out) == 0, out.getvalue()
    assert max(typed.held) == 1 and len(typed.held) >= 3, (typed.held, out.getvalue())
    assert served.holders() == before and served.hosting.member_leases.listed("") == []


def test_a_renewal_answered_with_something_else_ends_the_use(served, monkeypatch):
    from poolhouse import member_model
    from poolhouse.fleet.remote import Member

    real = Member._request

    def garbled(self, method, path, **how):
        return (200, b"<html>a captive portal</html>", {}) if path.endswith("/renew") else real(self, method, path, **how)

    monkeypatch.setattr(Member, "_request", garbled)
    served.hosting.member_leases.ttl_s = 2.0
    said = []
    with member_model.used(served.device, say=said.append) as taken:
        assert until(lambda: any(line.startswith("lost") for line in said), 15), said
        assert answered(taken.base_url, "GET", "/v1/models", serverkeys.for_url(taken.base_url))[0] == 503


@pytest.mark.parametrize("ttl", [0.0, 0.01, 1e9, float("nan")])
def test_a_lease_of_no_sane_length_is_not_taken(served, ttl):
    from poolhouse import member_model

    served.hosting.member_leases.ttl_s = ttl
    with pytest.raises(member_model.Unavailable, match="no lease this device takes"), member_model.used(served.device, say=lambda _line: None):
        pytest.fail(f"a lease of {ttl}s was taken")


@pytest.mark.redteam
def test_what_the_other_device_says_reaches_the_terminal_without_control_characters(served, monkeypatch):
    from poolhouse import member_model
    from poolhouse.fleet.member_leases import MemberLeases, Refused
    from poolhouse.fleet.remote import Member

    def refusing(self, *_args, **_how):
        raise Refused(409, "\x1b]0;owned\x07 no\r\n\u202e")

    monkeypatch.setattr(MemberLeases, "open", refusing)
    with pytest.raises(member_model.Unavailable) as said, member_model.used(served.device, say=lambda _line: None):
        pytest.fail("a refused lease was taken")
    assert "owned" in str(said.value) and str(said.value).isprintable(), repr(str(said.value))
    monkeypatch.setattr(Member, "health", lambda self: {"serving": [{"models": ["/m/one\x1b[2J.gguf"]}, {"models": [f"/m/{NAME}"]},
                                                                  {"models": ["/m/two.gguf"]}]})
    with pytest.raises(member_model.Unavailable) as listed:
        member_model.find(served.device)
    assert "two.gguf" in str(listed.value) and str(listed.value).isprintable(), repr(str(listed.value))


@pytest.mark.redteam
def test_the_program_s_own_credential_and_pool_fields_never_reach_the_other_device(served, monkeypatch):
    from poolhouse import member_model

    seen, real = [], InferProxy._proxy

    def noted(self, *call, **how):
        if self.path.startswith("/infer/"):
            seen.append({name.lower(): value for name, value in self.headers.items()})
        return real(self, *call, **how)

    monkeypatch.setattr(InferProxy, "_proxy", noted)
    with member_model.used(served.device, say=lambda _line: None) as taken:
        key = serverkeys.for_url(taken.base_url)
        address = urllib.parse.urlsplit(taken.base_url)
        conn = http.client.HTTPConnection(address.hostname, address.port, timeout=30)
        with contextlib.closing(conn):
            conn.request("GET", "/v1/models", headers={"X-Api-Key": key, "Authorization": f"Bearer {key}", "X-Poolhouse-Probe": "the program's",
                                                       "Cookie": "session=the-programs", "X-Kept": "passed on"})
            assert conn.getresponse().status == 200
    [fields] = seen
    assert fields["x-kept"] == "passed on" and "x-api-key" not in fields and "x-poolhouse-probe" not in fields and "cookie" not in fields
    assert not any(key in value for value in fields.values()), fields


def test_the_owner_s_claim_on_the_device_is_not_held_off_by_a_member_using_its_model(served):
    from poolhouse import member_model

    served.hosting.member_leases.ttl_s = 2.0
    broker, said = served.manager.broker, []
    with member_model.used(served.device, say=said.append):
        pid = recorded_servers(lease_file())[served.port]["pid"]
        for lease, manager in served.hosting.leases.pop(served.port):   # the owner is done with the model; only the member holds it
            manager.broker.drop(lease)
        assert procscan.alive(pid), "the member's hold keeps an idle model loaded"
        claim = broker.claim("gpu-training", os.getpid(), {"purpose": "the owner's training run"}, timeout=20)
        try:
            assert claim["granted"], claim
            assert until(lambda: not procscan.alive(pid))
            assert until(lambda: any(line.startswith("lost") for line in said)), said
        finally:
            broker.unclaim("gpu-training", os.getpid())


@pytest.mark.redteam
def test_the_owner_ends_members_leases_and_the_use_ends(served, monkeypatch):
    from poolhouse import member_model

    served.hosting.member_leases.ttl_s = 2.0
    local = Server(("127.0.0.1", 0), served.server.RequestHandlerClass)
    threading.Thread(target=local.serve_forever, daemon=True).start()
    monkeypatch.setattr(roster, "owner_token", lambda root=None: OWNER)
    lines, said = [], []
    monkeypatch.setattr(pool_cli, "say", lines.append)
    try:
        with member_model.used(served.device, say=said.append):
            assert pool_cli.main(["end-leases", "no-such-member", "--json", "--port", str(local.server_port)]) == 0, lines
            assert json.loads(lines[-1]) == {"ended": []}
            assert pool_cli.main(["end-leases", "--json", "--port", str(local.server_port)]) == 0, lines
            [ended] = json.loads(lines[-1])["ended"]
            assert ended["model"] == NAME
            assert until(lambda: any("the owner of that device ended this use" in line for line in said)), said
            assert served.hosting.member_leases.listed("") == []
    finally:
        local.shutdown()
        local.server_close()


def test_a_daemon_that_listens_on_its_own_machine_alone_uses_another_devices_model_and_takes_no_calls(two_nodes, tmp_path):  # noqa: F811
    from poolhouse import member_model
    from poolhouse.fleet.daemon import LOOPBACK, DaemonOptions, DaemonRuntime

    with serving(two_nodes, tmp_path, 1, bound=False) as shared:
        runtime = DaemonRuntime(DaemonOptions(compute_service=Keeper))
        runtime.listening, runtime.members = LOOPBACK, service_pool.Pool(two_nodes.a.state)
        runtime.identity = lambda: two_nodes.ids[0]
        keeper = runtime.keep_service()
        try:
            def bound():
                return any(row.fingerprint == two_nodes.ids[0].fingerprint for row in service_pool.Pool(two_nodes.a.state).services())

            assert until(bound)
            [mine] = [row for row in service_pool.Pool(two_nodes.a.state).services() if row.fingerprint == two_nodes.ids[0].fingerprint]
            assert not mine.answers
            two_nodes.settle()
            with member_model.used(shared.device, say=lambda _line: None) as taken:
                assert asked(taken.base_url).startswith(CANNED_MARKER)
        finally:
            keeper.close()


def test_a_device_that_takes_no_calls_is_refused_with_what_to_do(two_nodes, tmp_path):  # noqa: F811
    from poolhouse import member_model

    for device, identity in zip(two_nodes.devices, two_nodes.ids, strict=True):
        assert Keeper(device.state, lambda held=identity: held, lambda: service_pool.ASKS_ONLY).check()
    two_nodes.settle()
    with pytest.raises(member_model.Unavailable, match="while Poolhouse runs there"):
        member_model.find(two_nodes.fingerprint(two_nodes.b))
