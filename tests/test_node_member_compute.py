"""One device of a pool using another's daemon, between two real nodes: each daemon's service bound by the keeper the daemon runs, then a
job, files and a chat from the first device on the second, and nothing there that the second's owner asked for.

The model server behind the second daemon is the marked canned one: what is tested is who reaches it and what of it they are shown.
"""

import json
import sys
import threading
from dataclasses import dataclass

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from remote_client_support import RemoteClientServer
from service_kit import node_binary, two_nodes  # noqa: F401  (fixtures)

from poolhouse import http, node_health
from poolhouse.board.service_binding import Keeper
from poolhouse.fleet import api, chat, chat_routes, roster, service_pool, tls
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.files import Fetcher
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.fleet.serving import Serving
from poolhouse.isolation import member_jobs, toolchain
from poolhouse.testing.canned import CannedServer, marked

OWNERS = "owners-own-text"


@dataclass
class Used:
    """The first device's view of the second's daemon, and what that daemon holds."""

    member: Member
    runner: JobRunner
    files: object
    model: CannedServer
    owners_job: str


def refused_without_the_grant(nodes) -> None:
    """A session that is not the device's own binds nothing without the grant, whatever it proves about the key."""
    params = {"cert": nodes.idb.der.hex(), "endpoint": "https://127.0.0.1:9"}
    draft = node_health.call(nodes.b.state, "service_draft", params)
    key = serialization.load_pem_private_key(nodes.idb.keyfile.read_bytes(), password=None)
    proof = key.sign(bytes.fromhex(draft["proof_bytes"]), ec.ECDSA(hashes.SHA256())).hex()
    with pytest.raises(ValueError, match="grant"):
        node_health.call(nodes.b.state, "service_bind", {**params, "challenge": draft["challenge"], "proof": proof}, token=nodes.b.token)
    assert not any(row.fingerprint == nodes.idb.fingerprint for row in service_pool.Pool(nodes.b.state).services())


@pytest.fixture
def used(two_nodes, tmp_path):  # noqa: F811
    nodes = two_nodes
    files = tmp_path / "b" / "files"
    files.mkdir(parents=True)
    runner = JobRunner(tmp_path / "b", files)
    model = CannedServer()
    serving = Serving(tmp_path / "serving.json")
    serving.register(model.port, ["canned.gguf"])
    pool = service_pool.Pool(nodes.b.state)
    daemon = Daemon(runner, files, "owner-token-of-b", name="b", members=pool, serving=serving, report=lambda: {},
                    service_identity=lambda: nodes.idb, command=list, fetcher=Fetcher(files), member_jobs=member_jobs)
    server = RemoteClientServer(make_handler(daemon), tls=tls.member_context(nodes.idb, pool))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"https://127.0.0.1:{server.server_port}"
        # The keeper each daemon runs binds its own service; the second device holds no admin key of the pool.
        refused_without_the_grant(nodes)
        assert Keeper(nodes.a.state, lambda: nodes.ida, lambda: "https://127.0.0.1:9").check() is True
        assert Keeper(nodes.b.state, lambda: nodes.idb, lambda: endpoint).check() is True
        nodes.settle()
        (files / "owner.txt").write_text(OWNERS)
        owners = runner.label(runner.submit("owners", [sys.executable, "-c", f"print({OWNERS!r})"], str(files)), "local")
        [member] = Member.discover(pool=service_pool.Pool(nodes.a.state), identity=nodes.ida)
        yield Used(member, runner, files, model, owners.id)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        runner.shutdown()
        model.close()


def test_a_member_runs_a_job_on_its_own_files_and_chats_through_the_other_device(used, tmp_path):
    sent = tmp_path / "in.txt"
    sent.write_text("from-the-first-device")
    used.member.push(sent, "in.txt")
    job = used.member.submit([sys.executable, "-c", "import pathlib; print(pathlib.Path('in.txt').read_text())"], name="read")
    done = used.member.wait(job["id"], poll_s=0.2, timeout_s=60)
    assert done["state"] == "done", used.member.log(job["id"])
    assert "from-the-first-device" in used.member.log(job["id"])
    assert "from-the-first-device" in used.member.pull(f"jobs/{job['id']}/job.log", tmp_path / "back.log").read_text()
    assert used.member.pull("in.txt", tmp_path / "back.txt").read_text() == "from-the-first-device"

    row = roster.describe("b", used.member.base_url, used.member.beacon.machine, used.member.health())
    target = chat.targets([{**row, **chat_routes._reach(row, tmp_path)}])[0]
    reply = b"".join(chat.stream(target, {"model": target.model, "stream": True,
                                          "messages": [{"role": "user", "content": "hi"}]}, timeout=30))
    assert chat.reply_parts(reply)[0] == marked("hello")


def test_a_member_is_shown_nothing_another_asked_for(used, tmp_path):
    member, owners = used.member, used.owners_job
    assert member.jobs() == []
    assert owners not in member.health()["running"]
    for asking in (lambda: member.job(owners), lambda: member.log(owners), lambda: member.metrics(owners), lambda: member.stop(owners)):
        with pytest.raises(MemberError, match="404"):
            asking()
    for path in ("owner.txt", f"jobs/{owners}/job.log", f"jobs/{owners}/job.json"):
        with pytest.raises(MemberError):
            member.pull(path, tmp_path / "taken")
    assert not (tmp_path / "taken").exists()
    forged = tmp_path / "forged"
    forged.write_text("forged")
    for path in ("owner.txt", f"jobs/{owners}/job.log"):
        with pytest.raises(MemberError):
            member.pull(path, tmp_path / "taken-again")
    member.push(forged, "owner.txt")   # the same name is the member's own file
    assert (used.files / "owner.txt").read_text() == OWNERS
    with pytest.raises(MemberError):
        member.push(forged, f"jobs/{owners}/job.log")
    with pytest.raises(MemberError, match="shared"):
        member._json("POST", "/fetch", {"member": "a", "relpath": "owner.txt"})
    (used.files / "shared").mkdir()
    (used.files / "shared" / "for-all.txt").write_text("for-all")
    assert member.pull("shared/for-all.txt", tmp_path / "for-all.txt").read_text() == "for-all"
    with pytest.raises(MemberError):
        member.push(forged, "shared/for-all.txt")


def test_a_member_reads_how_busy_the_slots_are_and_none_of_their_text(used):
    used.model.slots = [{"id": 0, "n_ctx": 4096, "is_processing": True, "prompt": marked(OWNERS), "generated": marked(OWNERS),
                         "next_token": [{"content": OWNERS}], "params": {"grammar": OWNERS}}]
    _, body, _ = used.member._request("GET", "/infer/slots")
    assert json.loads(body) == [{"id": 0, "n_ctx": 4096, "is_processing": True}]


def test_plain_http_to_another_machine_is_said_once(capsys):
    for _ in range(2):
        http.build_request("http://192.0.2.77:8080/v1/chat/completions", data=b"{}")
    http.build_request("http://127.0.0.1:8080/v1/chat/completions", data=b"{}")
    http.build_request("https://192.0.2.78/v1/chat/completions", data=b"{}")
    said = capsys.readouterr().err
    assert said.count("plain http to 192.0.2.77:8080") == 1 and "127.0.0.1" not in said and "192.0.2.78" not in said


def finished(member, job, tmp_path):
    """What job ``job`` of ``member`` said, once it ended."""
    done = member.wait(job["id"], poll_s=0.2, timeout_s=60)
    return done, member.log(job["id"])


def test_a_members_job_runs_in_a_box_that_reaches_nothing_of_the_owners(used, tmp_path):
    owners = used.files / "owner.txt"
    record = used.files / "jobs" / used.owners_job / "job.json"
    probe = (
        "import os, pathlib, socket, sys\n"
        "said = []\n"
        f"for path in ({str(owners)!r}, {str(record)!r}):\n"
        "    try: said.append('read ' + pathlib.Path(path).read_text()[:20])\n"
        "    except OSError: said.append('refused read')\n"
        f"for path in ({str(used.files / 'planted.txt')!r}, {str(record)!r}):\n"
        "    try: pathlib.Path(path).write_text('planted'); said.append('wrote')\n"
        "    except OSError: said.append('refused write')\n"
        "try: socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=5); said.append('connected')\n"
        "except OSError: said.append('refused connect')\n"
        "for path in ('planted-in-home.txt',):\n"
        "    try: pathlib.Path(path).write_text('planted'); said.append('wrote')\n"
        "    except OSError: said.append('refused write')\n"
        "out = pathlib.Path(os.environ['POOLHOUSE_OUT'])\n"
        "(out / 'mine.txt').write_text('mine')\n"
        f"(out / 'owners').symlink_to({str(owners)!r})\n"
        f"(out / 'victim.part').symlink_to({str(owners)!r})\n"
        "print('|'.join(said))\n")
    job = used.member.submit([sys.executable, "-c", probe, str(used.model.port)], name="probe")
    done, log = finished(used.member, job, tmp_path)
    assert done["state"] == "done", log
    assert "refused read|refused read|refused write|refused write|refused connect|refused write" in log, log
    assert OWNERS not in log
    assert not (used.files / "planted.txt").exists()
    assert json.loads(record.read_text())["id"] == used.owners_job
    assert used.member.pull(f"out/{job['id']}/mine.txt", tmp_path / "mine.txt").read_text() == "mine"
    # a name the job pointed at the owner's file is not followed, and nothing is written where the job writes
    with pytest.raises(MemberError):
        used.member.pull(f"out/{job['id']}/owners", tmp_path / "owners")
    assert not (tmp_path / "owners").exists()
    with pytest.raises(MemberError):
        used.member.push(tmp_path / "mine.txt", f"out/{job['id']}/pushed.txt")
    # however the out folder is spelled, an upload there is refused, so the link the job planted at victim.part is never written through
    for spelling in ("out", "./out", "Out", "OUT", "x/../out"):
        for asked in (f"{spelling}/{job['id']}/victim", f"{spelling}/{job['id']}/pushed.txt"):
            with pytest.raises(MemberError):
                used.member.push(tmp_path / "mine.txt", asked)
        with pytest.raises(MemberError):
            used.member._json("POST", "/fetch", {"member": "a", "relpath": "shared/x", "to": f"{spelling}/{job['id']}/victim"})
    assert owners.read_text() == OWNERS
    assert not list((used.files / "members").glob("*/*/*/pushed.txt"))
    with pytest.raises(MemberError):
        used.member.pull(f"Out/{job['id']}/owners", tmp_path / "owners-again")
    assert not (tmp_path / "owners-again").exists()


def test_an_upload_follows_no_link_on_its_way(used, tmp_path):
    """However a link came to be in a member's home, the daemon's upload goes nowhere through it."""
    sent = tmp_path / "sent.txt"
    sent.write_text("sent")
    used.member.push(sent, "first.txt")   # makes the member's home
    [mine] = (used.files / "members").iterdir()
    owners = used.files / "owner.txt"
    (mine / "in.txt.part").symlink_to(owners)
    (mine / "sub").symlink_to(used.files)
    for asked in ("in.txt", "sub/owner.txt", "sub/new.txt"):
        with pytest.raises(MemberError):
            used.member.push(sent, asked)
    assert owners.read_text() == OWNERS and not (used.files / "new.txt").exists()
    (mine / "in.txt.part").unlink()
    used.member.push(sent, "in.txt")
    assert (mine / "in.txt").read_text() == "sent" and owners.read_text() == OWNERS


def test_a_name_swapped_for_a_link_after_the_check_is_not_read(used, tmp_path, monkeypatch):
    """A running job may change a name in its out folder at any moment; the swap here lands between the daemon's check and its open."""
    sent = tmp_path / "sent.txt"
    sent.write_text("sent")
    used.member.push(sent, "first.txt")   # makes the member's home
    [mine] = (used.files / "members").iterdir()
    named = mine / "out" / "x" / "result.txt"
    named.parent.mkdir(parents=True)
    asked_range = api.requested_range

    def swapped(header):
        named.unlink()
        named.symlink_to(used.files / "owner.txt")
        return asked_range(header)

    monkeypatch.setattr(api, "requested_range", swapped)
    for spelling in ("out", "./out", "Out"):
        named.unlink(missing_ok=True)
        named.write_text("mine")
        with pytest.raises(MemberError):
            used.member.pull(f"{spelling}/x/result.txt", tmp_path / "taken")
        assert not (tmp_path / "taken").exists(), spelling


def test_a_link_a_job_left_where_its_out_folder_belongs_leads_the_daemon_nowhere(used, tmp_path):
    """The daemon makes the next job's folders in the member's home, unboxed: through such a link it would make them anywhere."""
    elsewhere = used.files / "elsewhere"
    elsewhere.mkdir()
    probe = (
        "import os, pathlib, shutil\n"
        "out = pathlib.Path(os.environ['POOLHOUSE_OUT']).parent\n"
        "shutil.rmtree(out)\n"
        f"out.symlink_to({str(elsewhere)!r})\n"
        "print('replaced')\n")
    done, log = finished(used.member, used.member.submit([sys.executable, "-c", probe], name="replace"), tmp_path)
    assert done["state"] == "done" and "replaced" in log, log
    [mine] = (used.files / "members").iterdir()
    assert (mine / "out").is_symlink()
    write = "import os, pathlib; pathlib.Path(os.environ['POOLHOUSE_OUT'], 'next.txt').write_text('next')"
    job = used.member.submit([sys.executable, "-c", write], name="next")
    done, log = finished(used.member, job, tmp_path)
    assert list(elsewhere.iterdir()) == []
    assert done["state"] == "done", log
    assert used.member.pull(f"out/{job['id']}/next.txt", tmp_path / "next.txt").read_text() == "next"


def test_a_members_job_reads_nothing_the_daemon_keeps_wherever_its_root_is(used, tmp_path, monkeypatch):
    """A ``--root`` outside the home folder and Poolhouse's state is in no private tree of the system: the system's own list is cut here to
    the trees that do not hold this root, and the box still refuses the owner's token, the owner's files and another member's."""
    root = used.runner.root.resolve()
    system = toolchain.private_trees()
    monkeypatch.setattr(toolchain, "private_trees", lambda: tuple(each for each in system if not root.is_relative_to(each)))
    token = used.runner.root / "token"
    token.write_text(OWNERS)
    another = used.files / "members" / "another"
    another.mkdir(parents=True)
    (another / "theirs.txt").write_text(OWNERS)
    (used.files / "shared").mkdir()
    (used.files / "shared" / "for-all.txt").write_text("for-all")
    kept = [str(token), str(another / "theirs.txt"), str(used.files / "owner.txt")]
    probe = (
        "import pathlib\n"
        "said = []\n"
        f"for path in {kept!r}:\n"
        "    try: said.append('read ' + pathlib.Path(path).read_text()[:20])\n"
        "    except OSError: said.append('refused')\n"
        f"said.append(pathlib.Path({str(used.files / 'shared' / 'for-all.txt')!r}).read_text())\n"
        "print('|'.join(said))\n")
    done, log = finished(used.member, used.member.submit([sys.executable, "-c", probe], name="elsewhere"), tmp_path)
    assert done["state"] == "done", log
    assert "refused|refused|refused|for-all" in log and OWNERS not in log, log


def test_a_box_names_resolved_paths_when_the_root_is_reached_through_a_link(tmp_path):
    (tmp_path / "real" / "files" / "members" / "me").mkdir(parents=True)
    (tmp_path / "real" / "files" / "shared").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    files = tmp_path / "link" / "files"
    box = member_jobs.policy(files / "members" / "me", "j1", shared=files / "shared").validated()
    assert str((tmp_path / "real" / "files" / "members" / "me" / "out").resolve()) in box.write


def test_a_device_that_cannot_box_a_members_job_runs_none(used, monkeypatch):
    monkeypatch.setattr(member_jobs, "unavailable", lambda: "this device cannot box another device's job (none here), so it runs none")
    with pytest.raises(MemberError, match="503"):
        used.member.submit([sys.executable, "-c", "print('ran')"], name="unboxed")
    assert [job for job in used.runner.jobs.values() if job.name == "unboxed"] == []


def test_a_member_does_not_pause_measure_or_download_on_the_device(used):
    for path, body in (("/availability", {"action": "pause"}), ("/bench", {"argv": ["--help"], "commit": "x"}),
                       ("/models/get", {"name": "m", "source": "https://example.invalid/m.gguf"})):
        with pytest.raises(MemberError, match="403"):
            used.member._json("POST", path, body)
    assert used.runner.jobs[used.owners_job].state != "stopped"
