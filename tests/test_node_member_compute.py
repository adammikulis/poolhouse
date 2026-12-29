"""One device of a pool using another's daemon, between two real nodes: each daemon's service bound by the keeper the daemon runs, then a
job, files and a chat from the first device on the second, and nothing there that the second's owner asked for.

The model server behind the second daemon is the marked canned one: what is tested is who reaches it and what of it they are shown.
"""

import base64
import contextlib
import ctypes
import json
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from remote_client_support import RemoteClientServer
from service_kit import node_binary, two_nodes  # noqa: F401  (fixtures)

from poolhouse import home as state_home, http, node_health, sealing
from poolhouse.board.service_binding import Keeper
from poolhouse.fleet import (
    api,
    app_identity,
    chat,
    chat_routes,
    commands,
    deciding,
    roster,
    sdk_chat,
    service_pool,
    tls,
)
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.availability import Availability, parse_window
from poolhouse.fleet.files import Fetcher
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.measuring import BenchHost
from poolhouse.fleet.models import ModelError, Models
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.fleet.serving import Serving
from poolhouse.hub import remote as hub_remote
from poolhouse.isolation import member_box as members_box, toolchain
from poolhouse.media import inline
from poolhouse.net import inline_media
from poolhouse.speech.protocols import ProviderError
from poolhouse.testing.canned import CannedServer, marked

OWNERS = "owners-own-text"


class NoModelStarted:
    """Stands where the daemon starts a model server and starts none: it records what it was asked to start. Plumbing only."""

    def __init__(self):
        self.asked = []

    def already(self, name):
        return None

    def start(self, path, settings):
        self.asked.append(str(path))
        raise RuntimeError("canned: this plumbing test starts no model")


@dataclass
class Used:
    """The first device's view of the second's daemon, and what that daemon holds."""

    member: Member
    runner: JobRunner
    files: object
    model: CannedServer
    owners_job: str
    nodes: object = None
    ui: object = None
    store: object = None
    hosting: NoModelStarted = field(default_factory=NoModelStarted)
    schedule: Availability | None = None


def refused_without_a_session(nodes) -> None:
    """A caller that holds no registered session of the device binds nothing, whatever it proves about the key: a grant is no longer asked of a session."""
    params = {"cert": nodes.idb.der.hex(), "endpoint": "https://127.0.0.1:9"}
    draft = node_health.call(nodes.b.state, "service_draft", params)
    key = serialization.load_pem_private_key(nodes.idb.keyfile.read_bytes(), password=None)
    proof = key.sign(bytes.fromhex(draft["proof_bytes"]), ec.ECDSA(hashes.SHA256())).hex()
    with pytest.raises(ValueError, match="registered session"):
        node_health.call(nodes.b.state, "service_bind", {**params, "challenge": draft["challenge"], "proof": proof}, token="not-a-session-token")
    assert not any(row.fingerprint == nodes.idb.fingerprint for row in service_pool.Pool(nodes.b.state).services())


def asked_command(argv):
    """The daemon's own filter for the interpreter a member names ``python``; this plumbing test's other programs run as they are."""
    return commands.allowed(argv) if argv[:1] == ["python"] else list(argv)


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
    store = tmp_path / "models"
    store.mkdir()
    hosting = NoModelStarted()
    (tmp_path / "b" / "ui").mkdir()
    ui = SimpleNamespace(root=tmp_path / "b" / "ui", pool=pool, runner=runner, studio_identity=lambda: nodes.idb, signed_only=False)
    schedule = Availability()
    daemon = Daemon(runner, files, "owner-token-of-b", name="b", members=pool, serving=serving, report=lambda: {},
                    service_identity=lambda: nodes.idb, command=asked_command, fetcher=Fetcher(files), member_box=members_box, ui=ui,
                    models=Models([store], store), hosting=hosting, decide=deciding.Deciding(serving),
                    schedule=schedule, bench=BenchHost(runner, home=tmp_path / "b" / "bench", name="b"))
    server = RemoteClientServer(make_handler(daemon), tls=tls.member_context(nodes.idb, pool))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"https://127.0.0.1:{server.server_port}"
        # The keeper each daemon runs binds its own service; the second device holds no admin key of the pool.
        refused_without_a_session(nodes)
        assert Keeper(nodes.a.state, lambda: nodes.ida, lambda: "https://127.0.0.1:9").check() is True
        assert Keeper(nodes.b.state, lambda: nodes.idb, lambda: endpoint).check() is True
        nodes.settle()
        (files / "owner.txt").write_text(OWNERS)
        owners = runner.label(runner.submit("owners", [sys.executable, "-c", f"print({OWNERS!r})"], str(files)), "local")
        [member] = Member.discover(pool=service_pool.Pool(nodes.a.state), identity=nodes.ida)
        yield Used(member, runner, files, model, owners.id, nodes, ui, store, hosting, schedule)
    finally:
        if executions := getattr(ui, "studio_executions", None):
            executions.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        runner.shutdown()
        model.close()


def test_a_member_runs_a_job_on_its_own_files_and_chats_through_the_other_device(used, tmp_path):
    sent = tmp_path / "in.txt"
    sent.write_text("from-the-first-device")
    used.member.push(sent, "in.txt")
    job = used.member.submit([sys.executable, "-c", "import os, pathlib; print(pathlib.Path(os.environ['POOLHOUSE_FILES_ROOT'], 'in.txt').read_text())"], name="read")
    done = used.member.wait(job["id"], poll_s=0.2, timeout_s=60)
    assert done["state"] == "done", used.member.log(job["id"])
    assert "from-the-first-device" in used.member.log(job["id"])
    assert "from-the-first-device" in used.member.pull(f"jobs/{job['id']}/job.log", tmp_path / "back.log").read_text()
    assert used.member.pull("in.txt", tmp_path / "back.txt").read_text() == "from-the-first-device"

    row = roster.describe("b", used.member.base_url, used.member.beacon.machine, used.member.health())
    target = chat.targets([{**row, **chat_routes._reach(row, tmp_path)}])[0]
    reply = b"".join(sdk_chat.stream(target, {"model": target.model, "messages": [{"role": "user", "content": "hi"}]}))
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
        "for path in (os.path.join(os.environ['POOLHOUSE_FILES_ROOT'], 'planted-in-home.txt'),):\n"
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
        "try: shutil.rmtree(out); print('replaced')\n"
        "except OSError: print('kept')\n")
    done, log = finished(used.member, used.member.submit([sys.executable, "-c", probe], name="replace"), tmp_path)
    assert done["state"] == "done" and "kept" in log, log   # a job writes its own folder alone
    [mine] = (used.files / "members").iterdir()
    shutil.rmtree(mine / "out")
    (mine / "out").symlink_to(elsewhere)   # however it came to be there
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
    box = members_box.policy(files / "members" / "me", "j1", shared=files / "shared").validated()
    assert str((tmp_path / "real" / "files" / "members" / "me" / "out" / "j1").resolve()) in box.write


def test_a_device_that_cannot_box_a_members_job_runs_none(used, monkeypatch):
    monkeypatch.setattr(members_box, "unavailable", lambda: "this device cannot box another device's job (none here), so it runs none")
    with pytest.raises(MemberError, match="503"):
        used.member.submit([sys.executable, "-c", "print('ran')"], name="unboxed")
    assert [job for job in used.runner.jobs.values() if job.name == "unboxed"] == []


def test_a_member_pauses_the_device_and_lifts_none_of_the_owners_holds(used, monkeypatch):
    stopped, schedule = [], used.schedule
    monkeypatch.setattr(used.runner, "stop_running", lambda: stopped.append(True))
    assert used.member._json("POST", "/availability", {"action": "pause"})["available"] is False
    assert stopped == []   # a member's pause holds new work and ends none that runs
    assert used.member._json("POST", "/availability", {"action": "resume"})["available"] is True   # its own pause
    schedule.pause()                                  # the owner's, until switched back on
    schedule.windows.append(parse_window("00:00-23:59"))
    schedule.reserve("the owner", 600)
    held = schedule.paused_until
    for action in ({"action": "resume"}, {"action": "clear_windows"}, {"action": "window", "spec": "00:00-23:59", "busy": False}):
        with pytest.raises(MemberError, match="403"):
            used.member._json("POST", "/availability", action)
    used.member._json("POST", "/availability", {"action": "pause", "minutes": 1})
    used.member._json("POST", "/availability", {"action": "release", "holder": "the owner"})
    with pytest.raises(MemberError, match="400"):
        used.member._json("POST", "/availability", {"action": "reserve", "holder": "the owner", "seconds": 1})
    assert schedule.paused_until == held and len(schedule.windows) == 1 and schedule.held_by().holder == "the owner"
    assert schedule.held_by().until > time.time() + 500


def test_a_members_download_carries_none_of_the_owners_hub_token(used, monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "canary-hub-token")
    carried = []

    def recorded(self, name, *, source="", **_):
        carried.append((source, hub_remote.token()))
        raise ModelError("canned: this plumbing test downloads nothing")

    monkeypatch.setattr(Models, "ensure", recorded)
    with pytest.raises(MemberError, match="400"):
        used.member._json("POST", "/models/get", {"name": "m.gguf", "source": "hf:owner/repo/m.gguf"})
    assert carried == [("hf:owner/repo/m.gguf", "")] and hub_remote.token() == "canary-hub-token"


@pytest.mark.parametrize("module", ["poolhouse.bench", "poolhouse.fleet.calibration"])
def test_a_member_runs_each_job_kind_production_allows_in_the_box(used, tmp_path, module):
    job = used.member.submit([sys.executable, "-m", module, "--help"], name=module)
    done, log = finished(used.member, job, tmp_path)
    assert done["state"] == "done" and "usage" in log.lower(), log
    assert used.runner.jobs[job["id"]].confined


def test_a_members_uploaded_package_never_stands_in_for_poolhouse(used, tmp_path):
    planted = tmp_path / "planted.py"
    planted.write_text("raise SystemExit('planted-package-ran')\n")
    for name in ("poolhouse/__init__.py", "poolhouse/bench/__init__.py"):
        used.member.push(planted, name)
    job = used.member.submit([sys.executable, "-m", "poolhouse.bench", "--help"], name="planted")
    done, log = finished(used.member, job, tmp_path)
    assert done["state"] == "done" and "planted-package-ran" not in log, log


def test_a_member_benchmarks_the_device_in_its_box(used, tmp_path):
    bench_commit = BenchHost(used.runner, home=tmp_path / "unused").commit
    job = used.member._json("POST", "/bench", {"argv": ["--help"], "commit": bench_commit, "name": "bench:help"})
    done, log = finished(used.member, job, tmp_path)
    assert done["state"] == "done" and "usage" in log.lower(), log
    assert used.runner.jobs[job["id"]].confined


def sealed(member, path, body):
    """``body`` posted to ``path`` as a device execution request is: sealed, with the answer sealed too."""
    return member._request("POST", path, data=json.dumps(body).encode(),
                           options=http.Options(headers={sealing.HEADER: "2", "Content-Type": "application/json"}))


def test_a_member_names_a_model_and_never_opens_a_path(used, tmp_path):
    token = used.runner.root / "token"
    token.write_text(OWNERS)
    another = used.files / "members" / "another" / "theirs.txt"
    another.parent.mkdir(parents=True)
    another.write_text(OWNERS)
    for path in (used.files / "owner.txt", token, another):
        with pytest.raises(MemberError, match="404"):
            used.member._request("GET", "/models/" + urllib.parse.quote(str(path.resolve()), safe=""))
        with pytest.raises(MemberError, match="404"):
            used.member._json("POST", "/serve", {"model": str(path.resolve())})
    assert used.hosting.asked == []
    weights = (b"GGUF" + marked("weights").encode()).ljust(2 << 20, b".")
    (used.store / "canary.gguf").write_bytes(weights)
    assert used.member._request("GET", "/models/canary.gguf")[1] == weights
    with pytest.raises(MemberError, match="404"):   # a part of a name is no name
        used.member._json("POST", "/serve", {"model": "canar"})
    with pytest.raises(MemberError, match="502"):
        used.member._json("POST", "/serve", {"model": "canary.gguf"})
    assert used.hosting.asked == [str(used.store / "canary.gguf")]


def test_another_device_is_sent_no_model_file_that_leads_elsewhere_or_is_no_weights(used, tmp_path):
    credential = tmp_path / "keys" / "credential"
    credential.parent.mkdir()
    credential.write_bytes((b"GGUF" + OWNERS.encode()).ljust(2 << 20, b"k"))
    (used.store / "planted.gguf").symlink_to(credential)
    (used.store / "download.bin").write_bytes(OWNERS.encode().ljust(2 << 20, b"d"))
    (used.store / "blobs").mkdir()
    (used.store / "blobs" / "0001").write_bytes(b"GGUF".ljust(2 << 20, b"b"))
    (used.store / "cached.gguf").symlink_to(used.store / "blobs" / "0001")
    listed = {row["name"] for row in used.member.models()}
    assert listed == {"cached.gguf"}
    for name in ("planted.gguf", "download.bin"):
        with pytest.raises(MemberError, match="404"):
            used.member._request("GET", "/models/" + name)
        with pytest.raises(MemberError, match="404"):
            used.member._json("POST", "/serve", {"model": name})
    assert used.hosting.asked == []
    assert used.member._request("GET", "/models/cached.gguf")[1].startswith(b"GGUF")


def test_nothing_under_the_daemons_files_root_is_a_model_for_another_device(tmp_path):
    planted = tmp_path / "files" / "members" / "me" / "out" / "mine.gguf"
    planted.parent.mkdir(parents=True)
    planted.write_bytes(b"GGUF".ljust(2 << 20, b"."))
    store = Models([tmp_path], tmp_path / "store")
    assert store.for_another_device(tmp_path / "files").named("mine.gguf") is None
    assert store.for_another_device(tmp_path / "elsewhere").named("mine.gguf") is not None


def test_any_pool_device_sends_a_workflow_with_no_allow_list(used):
    asked = {"dispatch_id": "a" * 64, "spec_digest": "b" * 64}
    for path in ("executions/submit", "executions/status"):
        with pytest.raises(MemberError) as answered:
            sealed(used.member, "/studio/v1/" + path, asked)
        assert "403" not in str(answered.value), answered.value
    assert (used.files / "studio-device-resources").is_dir()


KEPT = ("Library/Keychains/login.keychain-db", ".ssh/id_canary", ".aws/credentials", ".config/gh/hosts.yml", ".poolhouse/token",
        ".cache/huggingface/token", ".netrc")
"""Where this account keeps keys, each by its place under the home folder."""


def _probe(paths):
    """A program that says of each of ``paths`` whether it read or listed it."""
    return ("import json, os\n"
            "said = {}\n"
            f"for path in {[str(path) for path in paths]!r}:\n"
            "    try:\n"
            "        os.listdir(path) if os.path.isdir(path) else open(path, 'rb').read(1)\n"
            "        said[path] = 'read'\n"
            "    except OSError:\n"
            "        said[path] = 'refused'\n"
            "print('SAID', json.dumps(said))\n")


def _aliases(paths):
    """``paths`` and, on a Mac, each as the data volume names it."""
    return [*paths, *(f"/System/Volumes/Data{path}" for path in paths)] if sys.platform == "darwin" else list(paths)


def _said(log):
    return json.loads(log.split("SAID", 1)[1].splitlines()[0])


@pytest.mark.skipif(sys.platform != "darwin", reason="a member's box is proven on macOS; Windows runs no other device's job")
def test_no_member_work_reads_a_key_by_any_name(used, tmp_path):
    canary = used.runner.root / "token"
    canary.write_text(OWNERS)
    person = pathlib.Path(os.path.realpath(state_home.user_home()))
    state = pathlib.Path(os.path.realpath(state_home.home()))
    # The test's own folders stand for Poolhouse's state; a credential place that exists in this isolated home is asked for as well.
    for place in KEPT:
        planted = person / place
        if not planted.exists() and "pytest-" in str(person):
            planted.parent.mkdir(parents=True, exist_ok=True)
            planted.write_text(OWNERS)
    asked = _aliases([str(canary.resolve()), str(state), "/Library/Keychains/System.keychain",
                      *(str(person / place) for place in KEPT if (person / place).exists())])
    asked = [path for path in asked if pathlib.Path(path).exists()]
    assert asked
    done, log = finished(used.member, used.member.submit([sys.executable, "-c", _probe(asked)], name="keys"), tmp_path)
    assert done["state"] == "done", log
    assert set(_said(log).values()) == {"refused"}, _said(log)
    staged = tmp_path / "work" / "resources"
    staged.mkdir(parents=True)
    (staged / "data").write_text("staged")
    output = tmp_path / "work" / "out"
    output.mkdir()
    box = members_box.confine_work("studio-remote-probe", output=output, staged=staged, python=pathlib.Path(sys.executable),
                                   hidden=(used.runner.root, used.files))
    probe = _probe([*asked, str((staged / "data").resolve())]) + "open('made', 'w').write('made')\n"
    ran = subprocess.run(box.wrap([os.path.realpath(sys.executable), "-c", probe]), env=box.env, cwd=output, capture_output=True,
                         text=True, check=False, timeout=60)
    assert ran.returncode == 0, ran.stderr
    said = _said(ran.stdout)
    assert said.pop(str((staged / "data").resolve())) == "read" and set(said.values()) == {"refused"}, said
    assert (output / "made").read_text() == "made"


SHARED_MEMORY = """
import _posixshmem, ctypes, os, sys
c = ctypes.CDLL(None, use_errno=True)
c.shmat.restype = ctypes.c_void_p
posix = "opened"
try:
    _posixshmem.shm_open(sys.argv[1], os.O_RDONLY, mode=0)
except OSError:
    posix = "refused"
at = c.shmat(int(sys.argv[2]), None, 0o10000)
print("SAID", "posix", posix, "sysv", "refused" if at in (None, ctypes.c_void_p(-1).value) else "attached")
"""


SERVICES = """
import ctypes, socket, sys
c = ctypes.CDLL(None)
bootstrap = ctypes.c_uint.in_dll(c, "bootstrap_port")
said = {}
for name in ("com.apple.SecurityServer", "com.apple.securityd.xpc", "com.apple.secd"):
    port = ctypes.c_uint(0)
    said[name] = c.bootstrap_look_up(bootstrap, name.encode(), ctypes.byref(port)) == 0
try:
    held = socket.socket(socket.AF_UNIX)
    held.connect(sys.argv[1])
    said["agent"] = True
except OSError:
    said["agent"] = False
print("SAID", sorted(name for name, reached in said.items() if reached))
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="a member's box is proven on macOS; Windows runs no other device's job")
def test_a_members_job_reaches_neither_the_keychain_service_nor_an_agent_socket(used, tmp_path):
    folder = pathlib.Path(tempfile.mkdtemp(prefix="ph-agent-", dir="/private/tmp"))   # a socket's path is short
    agent = folder / "agent.sock"   # stands where the SSH agent listens
    listener = socket.socket(socket.AF_UNIX)
    try:
        listener.bind(str(agent))
        listener.listen(4)
        argv = [sys.executable, "-c", SERVICES, str(agent)]
        outside = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
        assert "'agent'" in outside and "com.apple.SecurityServer" in outside, outside
        done, log = finished(used.member, used.member.submit(argv, name="services"), tmp_path)
        assert done["state"] == "done" and "SAID []" in log, log
    finally:
        listener.close()
        agent.unlink(missing_ok=True)
        folder.rmdir()


METAL = """
import ctypes
metal = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
metal.MTLCreateSystemDefaultDevice.restype = ctypes.c_void_p
objc.sel_registerName.restype = ctypes.c_void_p
objc.objc_getClass.restype = ctypes.c_void_p
def send(target, name, *args, kinds=()):
    call = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, *kinds)(("objc_msgSend", objc))
    return call(target, objc.sel_registerName(name), *args)
device = metal.MTLCreateSystemDefaultDevice()
queue = device and send(device, b"newCommandQueue")
source = send(objc.objc_getClass(b"NSString"), b"stringWithUTF8String:", b"kernel void k(device float *a [[buffer(0)]]) { a[0] = 1; }",
              kinds=(ctypes.c_char_p,))
library = device and send(device, b"newLibraryWithSource:options:error:", source, None, None,
                          kinds=(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p))
print("SAID", bool(device), bool(queue), bool(library))
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="Metal is macOS's")
def test_a_members_job_opens_the_gpu_and_compiles_a_shader_in_its_box(used, tmp_path):
    outside = subprocess.run([sys.executable, "-c", METAL], capture_output=True, text=True, check=False).stdout
    if "SAID True True True" not in outside:
        pytest.skip("this computer opens no Metal device outside a box either")
    done, log = finished(used.member, used.member.submit([sys.executable, "-c", METAL], name="metal"), tmp_path)
    assert done["state"] == "done" and "SAID True True True" in log, log


@pytest.mark.skipif(sys.platform != "darwin", reason="a member's box is proven on macOS; Windows runs no other device's job")
def test_a_members_job_reaches_no_shared_memory_made_outside_it(used, tmp_path):
    import _posixshmem

    c = ctypes.CDLL(None, use_errno=True)
    name = f"/ph-{uuid.uuid4().hex[:20]}"
    descriptor = _posixshmem.shm_open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR, mode=0o600)
    segment = c.shmget(0, 4096, 0o1600)   # IPC_PRIVATE, IPC_CREAT: this test's own segment
    try:
        assert segment >= 0, ctypes.get_errno()
        argv = [sys.executable, "-c", SHARED_MEMORY, name, str(segment)]
        outside = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
        assert "posix opened sysv attached" in outside
        done, log = finished(used.member, used.member.submit(argv, name="shm"), tmp_path)
        assert done["state"] == "done" and "posix refused sysv refused" in log, log
    finally:
        os.close(descriptor)
        _posixshmem.shm_unlink(name)
        if segment >= 0:
            c.shmctl(segment, 0, None)   # IPC_RMID


def test_a_members_job_is_given_none_of_the_daemons_input(used, tmp_path):
    typed = tmp_path / "typed.txt"
    typed.write_text(OWNERS)
    kept = os.dup(0)
    try:
        with typed.open() as handle:
            os.dup2(handle.fileno(), 0)
            job = used.member.submit([sys.executable, "-c", "import sys; print('got[' + sys.stdin.read() + ']')"], name="stdin")
            done, log = finished(used.member, job, tmp_path)
    finally:
        os.dup2(kept, 0)
        os.close(kept)
    assert done["state"] == "done" and "got[]" in log, log


def running(pid, marker):
    """Whether ``pid`` is still the live process whose command names ``marker``."""
    said = subprocess.run(["ps", "-o", "stat=,command=", "-p", str(pid)], capture_output=True, text=True, check=False).stdout
    return marker in said and not said.lstrip().startswith("Z")


@pytest.mark.skipif(sys.platform != "darwin", reason="a member's job is followed by the kernel's fork reports, which macOS sends")
@pytest.mark.parametrize("ending", ["stopped", "done"])
def test_a_process_that_left_a_members_job_group_ends_with_the_job(used, tmp_path, ending):
    marker = f"poolhouse-test-{uuid.uuid4().hex}"
    probe = (
        "import subprocess, sys, time\n"
        f"left = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)  # {marker}'], start_new_session=True,\n"
        "                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "time.sleep(1)\n"
        "print('left', left.pid, flush=True)\n"
        f"time.sleep({120 if ending == 'stopped' else 1})\n")
    job = used.member.submit([sys.executable, "-c", probe], name=ending)
    pid, until = 0, time.monotonic() + 60
    while not pid and time.monotonic() < until:
        words = used.member.log(job["id"]).split()
        pid = int(words[words.index("left") + 1]) if "left" in words else 0
        time.sleep(0.1)
    assert pid, used.member.log(job["id"])
    try:
        if ending == "stopped":
            used.member.stop(job["id"])
        done, log = finished(used.member, job, tmp_path)
        assert done["state"] == ending, log
        until = time.monotonic() + 30
        while running(pid, marker) and time.monotonic() < until:
            time.sleep(0.1)
        assert not running(pid, marker), f"process {pid} outlived its job"
    finally:
        if running(pid, marker):   # only the process this test's own job started, known by its pid and marker
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


@pytest.mark.skipif(sys.platform != "darwin", reason="the paths are macOS's")
def test_a_members_job_reads_none_of_what_the_owner_installed_or_set_up(used, tmp_path):
    probe = (
        "import os, pathlib\n"
        "said = []\n"
        "for ask in (lambda: os.listdir('/opt'), lambda: os.listdir('/Library/LaunchDaemons'), lambda: os.listdir('/private/etc'),\n"
        "            lambda: os.listdir('/private/var/log'), lambda: os.listdir('/Applications')):\n"
        "    try: ask(); said.append('read')\n"
        "    except OSError: said.append('refused')\n"
        "print('|'.join(said))\n")
    done, log = finished(used.member, used.member.submit([sys.executable, "-c", probe], name="system"), tmp_path)
    assert done["state"] == "done", log
    assert "refused|refused|refused|refused|refused" in log, log


def test_a_members_model_call_names_nothing_outside_itself(used):
    def call(content):
        body = {"model": "canned.gguf", "messages": [{"role": "user", "content": content}]}
        return used.member._request("POST", "/infer/v1/chat/completions", data=json.dumps(body).encode(),
                                    options=http.Options(headers={"Content-Type": "application/json"}))

    before = len(used.model.requests)
    for content in ([{"type": "image_url", "image_url": {"url": "http://192.0.2.9/canary.png"}}],
                    [{"type": "image_url", "image_url": "/private/etc/hosts"}],
                    [{"type": "image", "image": str(used.files / "owner.txt")}],
                    [{"type": "input_audio", "input_audio": {"data": "/private/etc/hosts", "format": "wav"}}],
                    [{"type": "file", "file": {"path": "/private/etc/hosts"}}],
                    [{"image": "/private/etc/hosts"}]):
        with pytest.raises(MemberError, match="400"):
            call(content)
    assert len(used.model.requests) == before
    for loose in ({"images": ["/private/etc/hosts"]}, {"image_data": [{"url": "http://192.0.2.9/x"}]},
                  {"prompt": {"prompt_string": "q", "multimodal_data": ["/private/etc/hosts"]}}):
        with pytest.raises(MemberError, match="400"):
            used.member._json("POST", "/infer/completion", loose)
    assert len(used.model.requests) == before
    assert call([{"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="}}])[0] == 200
    assert len(used.model.requests) == before + 1


def test_a_public_link_is_fetched_into_the_request_and_a_private_one_is_not():
    asked = {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://pictures.example/a.png"}},
                                                      {"type": "image", "source": {"type": "url", "url": "https://pictures.example/b"}}]}]}
    got = inline_media.carried(asked, lambda url: ("image/png", base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')))
    inline.inline_bytes(got)
    first, second = got["messages"][0]["content"]
    assert first["image_url"]["url"] == "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    assert second["source"] == {"type": "base64", "media_type": "image/png", "data": 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='}
    for private in ("http://127.0.0.1:9/key", "http://192.168.1.1/key", "http://169.254.169.254/key"):
        with pytest.raises(ValueError, match="public address"):
            inline_media.carried({"type": "image_url", "image_url": private})


def test_a_member_is_given_no_proof_that_it_is_this_daemon(used):
    _, body, _ = used.member._request("GET", "/health", options=http.Options(headers={app_identity.HEADER: "ab" * 32}))
    assert json.loads(body)["ok"] is True and "proof" not in json.loads(body)


def test_a_member_chooses_the_speech_provider_and_the_decision_backend(used, monkeypatch):
    asked = []

    def heard(*args, **kwargs):
        asked.append(kwargs["provider"])
        raise ProviderError("canned: this plumbing test runs no model")

    def decided(*args, **kwargs):
        asked.append(kwargs["config"].backend)
        raise ValueError("canned: this plumbing test runs no model")

    monkeypatch.setattr(api, "transcribe", heard)
    monkeypatch.setattr(deciding.router, "decide", decided)
    with pytest.raises(MemberError, match="503"):
        used.member._request("POST", "/speech/transcribe?provider=canary", data=b"canary")
    with pytest.raises(MemberError, match="400"):
        used.member._json("POST", "/decide", {"question": "q", "options": ["a", "b"], "backend": "pointer"})
    assert asked == ["canary", "pointer"]
