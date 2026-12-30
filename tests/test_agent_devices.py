"""A person's view of agent runs from another device of the pool, between two real nodes: the daemon of the device that runs them answers over
the pool's own connection, and only for a project that device gave the other, to a person of the other (`poolhouse.agent_devices`).

PLUMBING ONLY: nodes, daemon, certificates, boards, sharing and records are real; the run is written by the test, no model and no harness ran, the
start command is a canned stand-in, and every word standing in for a model's says it is `[CANNED RESPONSE, NOT A MODEL]`.
"""

import subprocess
import sys
import threading
import uuid
from types import SimpleNamespace

import pytest
from agent_job_kit import began
from remote_client_support import RemoteClientServer
from service_kit import node_binary, two_nodes  # noqa: F401  (fixtures)

from poolhouse import agent_devices, agent_job_record, node_health
from poolhouse.board import person, place, session as sessions
from poolhouse.board.service_binding import Keeper
from poolhouse.fleet import service_pool, tls
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.remote import Member, MemberError

CANNED = "[CANNED RESPONSE, NOT A MODEL]"


@pytest.fixture
def pooled(two_nodes, tmp_path, monkeypatch):  # noqa: F811
    """Node ``a`` runs agents on a project and serves its daemon; node ``b``, the phone here, holds no project."""
    nodes = two_nodes
    registered = person.on

    def as_its_own_computer(node, board):
        """Two computers name their person's sessions from different terminals; one test process has one, so each node is given its own."""
        monkeypatch.setattr(person, "terminal_id", lambda: f"plumbing-{node.state.parent.name}-{node.state.name}")
        return registered(node, board)

    monkeypatch.setattr(person, "on", as_its_own_computer)
    files = tmp_path / "files"
    files.mkdir()
    runner = JobRunner(tmp_path / "a", files)
    pool = service_pool.Pool(nodes.a.state)
    daemon = Daemon(runner, files, "owner-token-of-a", name="a", members=pool, report=lambda: {}, service_identity=lambda: nodes.ida)
    server = RemoteClientServer(make_handler(daemon), tls=tls.member_context(nodes.ida, pool))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert Keeper(nodes.a.state, lambda: nodes.ida, lambda: f"https://127.0.0.1:{server.server_port}").check() is True
        assert Keeper(nodes.b.state, lambda: nodes.idb, lambda: "https://127.0.0.1:9").check() is True
        nodes.settle()
        yield nodes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        runner.shutdown()


def a_run(tmp_path, name, pid=None):
    """A project of node ``a`` with one live run on it; its board."""
    tree = tmp_path / name
    tree.mkdir()
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    client = agent_devices.client_of(node_health.default_state())
    board = place.take(client, tree, tree.resolve())
    child = sessions.register(client, board, sessions.Native("", "claude-code", f"run-{uuid.uuid4().hex[:8]}")).name
    agent_job_record.save(agent_job_record.AgentJob(child, "lead-1", board, f"PLUMBING task of {name}", str(tree), "Plumbing-Q4.gguf"))
    began(child, pid)
    agent_job_record.set_phase(child, "working", "alias")
    agent_job_record.append(child, "text", text=f"{CANNED} of {name}")
    return SimpleNamespace(name=child, board=board)


def phone_name(nodes):
    return next(m["name"] for m in node_health.call(nodes.a.state, "pool_status")["members"] if not m["self"])


def give(nodes, board, shared=True):
    person.on(agent_devices.client_of(nodes.a.state), board).call("board_share", device=nodes.fingerprint(nodes.b), board=board, shared=shared)


def test_a_person_on_another_device_sees_steers_and_stops_only_the_runs_of_a_given_project(pooled, tmp_path, monkeypatch, request):
    nodes = pooled
    # the run to be stopped has a process of its own to end; the other stands for one by the test's own
    runner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
    threading.Thread(target=runner.wait, daemon=True).start()
    request.addfinalizer(runner.kill)
    given, kept = a_run(tmp_path, "given", runner.pid), a_run(tmp_path, "kept")
    phone = agent_devices.Asking(service_pool.Pool(nodes.b.state), nodes.idb)
    host = nodes.fingerprint(nodes.a)

    [device] = phone.everywhere()
    assert (device["device"], device["runs"], device["projects"], device.get("error")) == (host, [], [], None), device

    give(nodes, given.board)
    [device] = phone.everywhere()
    assert [run["name"] for run in device["runs"]] == [given.name], device
    assert device["projects"] == [{"board": given.board, "name": "given"}]
    seen = phone.ask(host, {"op": "read", "name": given.name})
    assert [event["text"] for event in seen["events"] if event["kind"] == "text"] == [f"{CANNED} of given"]
    for question in ({"op": "read", "name": kept.name}, {"op": "steer", "name": kept.name, "text": "PLUMBING"},
                     {"op": "stop", "name": kept.name}, {"op": "start", "project": kept.board, "task": "PLUMBING"}):
        with pytest.raises(agent_devices.Refused) as no:
            phone.ask(host, question)
        assert no.value.status in (403, 404), question

    assert phone.ask(host, {"op": "steer", "name": given.name, "text": "PLUMBING look here"})["sent"]
    [sent] = [event for event in agent_job_record.every(given.name) if event["kind"] == "steer"]
    assert sent["owner"] is False and sent["text"].startswith(f"From a person on the pool device {phone_name(nodes)}: PLUMBING"), sent

    ran = []

    def canned_run(argv, **options):
        ran.append((argv[-6:], options["cwd"]))
        return SimpleNamespace(returncode=0, stdout=CANNED, stderr="")

    with monkeypatch.context() as patched:
        patched.setattr(agent_devices, "subprocess", SimpleNamespace(run=canned_run, TimeoutExpired=subprocess.TimeoutExpired))
        assert phone.ask(host, {"op": "start", "project": given.board, "task": "PLUMBING new task"}) == {"started": CANNED}
    assert ran == [(["job", "start", "--task", "PLUMBING new task", "--project", str((tmp_path / "given").resolve())],
                    str((tmp_path / "given").resolve()))]

    assert phone.ask(host, {"op": "stop", "name": given.name}) == {"stopped": True}
    assert agent_job_record.view(given.name)["live"] is False and agent_job_record.view(kept.name)["live"] is True

    give(nodes, given.board, shared=False)
    [device] = phone.everywhere()
    assert device["runs"] == [] and device["projects"] == [], device
    with pytest.raises(agent_devices.Refused):
        phone.ask(host, {"op": "read", "name": given.name})


def test_a_device_without_its_persons_key_and_a_removed_device_are_given_nothing(pooled, tmp_path):
    nodes = pooled
    run = a_run(tmp_path, "given")
    give(nodes, run.board)
    phone = agent_devices.Asking(service_pool.Pool(nodes.b.state), nodes.idb)
    [row] = phone.devices()
    member = Member.from_binding(row, pool=phone.pool, identity=phone.identity)
    client = agent_devices.client_of(nodes.b.state)

    # an agent of the device, with a key of its own written on the device board by its own session
    agent = sessions.register(client, place.DEVICE, sessions.Native("", "claude-code", "plumbing-agent"))
    key = "a" * 64
    theirs = sessions.Session(client, place.DEVICE, agent.token, agent.name)
    theirs.post(agent_devices.KEYS, "note", agent_devices._digest(nodes.fingerprint(nodes.b), key))
    theirs.call("sync_now")
    for asked in ({"op": "list", "key": key}, {"op": "list"}, {"op": "read", "name": run.name, "key": "b" * 64}):
        with pytest.raises(MemberError, match="403"):
            member.agent_runs(asked)

    assert [each["name"] for each in phone.ask(row.device, {"op": "list"})["runs"]] == [run.name]
    held = phone._key()
    nodes.a.person.remove_member(nodes.a, nodes.fingerprint(nodes.b))   # the removal the pool's admin signs
    with pytest.raises((MemberError, PermissionError)):
        member.agent_runs({"op": "list", "key": held})


def test_the_start_command_is_one_the_command_line_takes():
    from poolhouse import jobs
    argv = jobs.module_command("poolhouse.cli", ["job", "start", "--help"], same_interpreter=True)
    said = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True).stdout
    assert all(word in said for word in ("--task", "--project", "--edit")), said


def test_another_devices_answer_cannot_name_itself_or_put_a_path_where_the_page_builds_a_route(monkeypatch):
    """PLUMBING: the far answer is canned here, as a hostile member could write it."""
    mine, run, project = "a" * 64, {"name": "claude-0a0a0a", "task": CANNED, "detail": ""}, {"board": "demo-1a2b3c", "name": "demo"}
    told = {"device": "../bench/stop", "name": "<b>another</b>", "extra": 1, "error": {"not": "text"},
            "runs": [run, {**run, "name": "../../bench/stop"}, {**run, "task": 7}, "x", {"task": CANNED}],
            "projects": [project, {**project, "board": "../x"}, {**project, "name": None}]}
    asking = agent_devices.Asking(None)
    monkeypatch.setattr(asking, "devices", lambda: [SimpleNamespace(device=mine, name="b")])
    monkeypatch.setattr(asking, "ask", lambda *_: told)
    assert asking.everywhere() == [{"device": mine, "name": "b", "runs": [run], "projects": [project]}]
    told.update(runs="x", projects=None, error="refused")
    assert asking.everywhere() == [{"device": mine, "name": "b", "runs": [], "projects": [], "error": "refused"}]


def test_a_phone_that_only_asks_is_never_called(monkeypatch):
    """PLUMBING: the node's service rows are canned. A call to the phone's address would fail for every other member found with it."""
    from poolhouse.fleet import service_pool as pools

    phone = pools.Binding("0" * 32, "a" * 64, "phone", pools.ASKS_ONLY, "00", "b" * 64, "0" * 32, "compute", "owner")
    rows = SimpleNamespace(services=lambda: [phone], own=lambda _identity: SimpleNamespace(device="c" * 64))
    assert Member.discover(pool=rows, identity=SimpleNamespace(fingerprint="d" * 64)) == []
    assert agent_devices.Asking(rows).devices() == []
