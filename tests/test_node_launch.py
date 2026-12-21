"""The node launcher with real processes: start on demand, kill -9, checksum refusal, upgrade swap and rollback."""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psutil
import pytest
from node_kit import runner_binary

from poolhouse import (
    leasetable,
    node_binary,
    node_launch,
    node_supervise,
    procscan,
    runtime,
    runtime_age,
    runtime_store,
    worktreerules,
)
from poolhouse.lock import held_by, only_one
from poolhouse.node_health import call, node_health

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.slow


@pytest.fixture(scope="session")
def built() -> Path:
    """The node binary the runner built before the run."""
    return runner_binary()


@pytest.fixture
def home(monkeypatch):
    """A short state root (a unix socket path is limited to about 100 bytes), with every node in it stopped afterwards."""
    root = Path(tempfile.mkdtemp(prefix="mln"))
    (root / "starts.log").touch(mode=0o600)
    monkeypatch.setenv("POOLHOUSE_HOME", str(root))
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    source = root / "source"
    subprocess.run(["git", "init", "-q", "-b", "dev", str(source)], check=True)
    from test_runtime_trust import commit, git

    head = commit(source, "source")
    git(source, "update-ref", "refs/remotes/origin/dev", head)
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    runtime_store.write_state({"checkout": str(source)})
    yield root
    node_launch.stop_node(root / "node", wait_s=5)
    shutil.rmtree(root, ignore_errors=True)


def install_runtime(binary: Path, name: str, *, select: bool = True) -> Path:
    """A runtime tree holding ``binary`` as its node, selected the way `runtime.publish` writes it."""
    prefix = runtime.directory() / (name * 40)[:40] / uuid.uuid4().hex
    prefix.mkdir(parents=True)
    source = Path(runtime_store.read_state()["checkout"])
    from test_runtime_trust import git

    actual = prefix / "actual-node"
    shutil.copyfile(binary, actual)
    actual.chmod(0o700)
    wrapper = prefix / "launch.py"
    ledger = source.parent / "starts.log"
    digest = node_binary.sha256(actual)
    wrapper.write_text(
        f"#!{sys.executable} -I\n"
        "import hashlib,os,sys\n"
        f"log={str(ledger)!r};binary={str(actual)!r};digest={digest!r}\n"
        "assert os.stat(log).st_size <= 4096\n"
        "assert sys.argv.count('--state')==1\n"
        "state=sys.argv[sys.argv.index('--state')+1]\n"
        "scope=hashlib.sha256(os.path.realpath(state).encode()).hexdigest()\n"
        "with open(log,'ab') as out:out.write(f'{os.getpid()} {os.getppid()} {scope}\\n'.encode('ascii'))\n"
        "h=hashlib.sha256()\n"
        "with open(binary,'rb') as stream:\n"
        " while block:=stream.read(1<<20):h.update(block)\n"
        "assert h.hexdigest()==digest\n"
        "os.execv(binary,[binary,*sys.argv[1:]])\n",
        encoding="utf-8")
    wrapper.chmod(0o700)
    node_binary.install(prefix, wrapper, commit=git(source, "rev-parse", "HEAD"))
    if select:
        with only_one(worktreerules.cutover_lock(source), timeout=15, note="test runtime selection"):
            (runtime.directory() / "selected.json").write_text(json.dumps({"prefix": str(prefix)}), encoding="utf-8")
    return prefix


def clients(state: Path, count: int) -> list[subprocess.Popen]:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    return [subprocess.Popen([sys.executable, "-m", "poolhouse.node_launch", "ensure", "--state", str(state)], env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(count)]


def processes(state: Path) -> list[str]:
    nodes, supervisors = set(), set()
    scope = hashlib.sha256(str(state.resolve()).encode()).hexdigest()
    with (state.parent / "starts.log").open("rb") as stream:
        data = stream.read(4097)
    assert len(data) <= 4096, "owned node launch ledger exceeds its bound"
    for line in data.decode("ascii").splitlines():
        match = re.fullmatch(r"([1-9][0-9]{0,9}) ([1-9][0-9]{0,9}) ([0-9a-f]{64})", line)
        assert match is not None, "owned node launch ledger is malformed"
        if match.group(3) != scope:
            continue
        node, supervisor = map(int, match.groups()[:2])
        nodes.add(node)
        supervisors.add(supervisor)
    run = node_supervise.running(state)
    for field, found in (("pid", nodes), ("supervisor", supervisors)):
        if field in run:
            pid = run[field]
            assert type(pid) is int and pid > 0, "owned node run PID is malformed"
            found.add(pid)
    lock = state / node_supervise.LOCK
    if lock.exists() and (holder := held_by(lock)):
        match = re.fullmatch(r"pid ([1-9][0-9]{0,9})(?: .*)?", holder)
        assert match is not None, "owned supervisor lock PID is malformed"
        supervisors.add(int(match.group(1)))
    return [*(f"{pid} poolhouse-node run" for pid in sorted(nodes) if _alive(pid)),
            *(f"{pid} node_launch supervise" for pid in sorted(supervisors) if _alive(pid))]


def _alive(pid: int) -> bool:
    if not procscan.alive(pid):
        return False
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def board(state: Path) -> tuple[str, str]:
    """A session on the board `demo`: its name and token."""
    said = call(state, "register", {"model": "claude-sonnet-5-5", "harness": "claude-code", "session": "launcher-test"}, board="demo")
    return said["name"], said["token"]


def posts(state: Path, token: str) -> list[str]:
    read = call(state, "read", {"since": {}, "limit": 100}, board="demo", token=token)
    return [e["fields"]["body"] for e in read["entries"] if e["kind"] == "message"]


def post(state: Path, token: str, text: str) -> None:
    call(state, "post", {"kind": "message", "fields": {"type": "status", "body": text}}, board="demo", token=token)


def waited(what: str, ready, seconds: float = 15.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (found := ready()):
            return found
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def selected_node(state: Path, prefix: Path):
    """Observe the selected binary answering, rather than an intermediate swap report."""
    found = node_launch.status(state)
    return found if found.get("healthy") and found.get("sha256") == node_binary.record_of(prefix)["sha256"] else None


def broken_node(home: Path):
    attempted, binary = home / "broken-attempted", home / "broken"
    assert not attempted.exists()
    binary.write_text(f"#!{sys.executable}\nfrom pathlib import Path\n"
                      f"Path({str(attempted)!r}).write_text('attempted')\nraise SystemExit(3)\n", encoding="utf-8")
    binary.chmod(0o700)
    return binary, attempted


def recovered_node(state: Path, previous: Path, attempted: Path):
    found = selected_node(state, previous)
    return found if (found and found["pinned"] and attempted.exists()
                     and attempted.read_text() == "attempted") else None


def test_fixture_selection_waits_for_the_same_runtime_boundary(home, built, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    first = install_runtime(built, "a")
    entered = threading.Event()
    real_lock = only_one

    def observed_lock(path, **options):
        assert path == worktreerules.cutover_lock(home / "source")
        entered.set()
        return real_lock(path, **options)

    monkeypatch.setitem(install_runtime.__globals__, "only_one", observed_lock)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with real_lock(worktreerules.cutover_lock(home / "source"), note="held test cutover"):
            pending = executor.submit(install_runtime, built, "b")
            assert entered.wait(5), "selection writer did not reach the shared boundary"
            assert not pending.done()
            assert runtime.selection_prefix() == first
        second = pending.result(timeout=5)
    assert runtime.selection_prefix() == second


def test_eight_clients_start_exactly_one_node(home, built):
    install_runtime(built, "a")
    state = home / "node"
    runs = clients(state, 8)
    results = [run.communicate(timeout=60) for run in runs]
    assert [run.returncode for run in runs] == [0] * 8, results
    pids = {json.loads(out)["pid"] for out, _ in results}
    assert len(pids) == 1
    lines = processes(state)
    assert len([line for line in lines if "poolhouse-node run" in line]) == 1, lines
    assert len([line for line in lines if "node_launch supervise" in line]) == 1, lines
    health = node_launch.status(state)
    assert health["healthy"] and health["supervised"] and health["pid"] in pids and health["version"]
    assert health["uptime_s"] is not None and health["socket"].endswith("node.sock")


def test_kill_9_restarts_the_node_with_the_board_intact(home, built):
    install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    _, token = board(state)
    for index in range(5):
        post(state, token, f"row {index}")
    first = node_health(state)["pid"]
    os.kill(first, signal.SIGKILL)
    after = waited("a new node", lambda: (h := node_health(state)) and h["pid"] != first and h)
    assert after["pid"] != first
    again = call(state, "register", {"model": "claude-sonnet-5-5", "harness": "claude-code", "session": "launcher-test"}, board="demo")
    assert again["name"] and sorted(posts(state, again["token"])) == [f"row {i}" for i in range(5)]
    # ensure_node finds the restarted node and starts nothing more
    assert node_launch.ensure_node(state)["pid"] == after["pid"]
    assert len([line for line in processes(state) if "poolhouse-node run" in line]) == 1


def carried_by(home: Path, binary: Path, bundle: str) -> Path:
    """The node a bundle carries, a wrapper round ``binary`` whose checksum is that bundle's own."""
    carried = home / "unpacked" / bundle / node_binary.name()
    carried.parent.mkdir(parents=True)
    carried.write_text(f"#!{sys.executable} -I\nimport os,sys\n# {bundle}\nos.execv({str(binary)!r},[{str(binary)!r},*sys.argv[1:]])\n",
                       encoding="utf-8")
    carried.chmod(0o700)
    return carried


def test_a_bundle_upgrade_replaces_the_running_node_with_the_one_it_carries(home, built, monkeypatch):
    runtime_store.write_state({})  # a bundle's user has no checkout, so no supervisor follows a new pointer
    state = home / "node"
    assert node_launch.default_state() == state
    old, new = carried_by(home, built, "old"), carried_by(home, built, "new")
    monkeypatch.setattr(node_binary, "shipped", lambda: old)
    assert node_launch.start_carried() == ""
    before = node_health(state)["pid"]
    assert node_supervise.running(state)["sha256"] == node_binary.sha256(old)
    monkeypatch.setattr(node_binary, "shipped", lambda: new)
    assert node_launch.start_carried() == ""
    after = node_health(state)["pid"]
    assert node_supervise.running(state)["sha256"] == node_binary.sha256(new)
    assert after != before and not procscan.alive(before)
    assert node_launch.start_carried() == "" and node_health(state)["pid"] == after, "the same bundle again leaves its node running"
    node_supervise.point(state, built, node_binary.sha256(built))
    assert node_launch.start_carried() == "" and node_health(state)["pid"] == after, "a node somebody chose is not the bundle's to replace"


def test_a_binary_that_does_not_match_its_checksum_is_refused(home, built):
    prefix = install_runtime(built, "a")
    with node_binary.location(prefix).open("ab") as stream:
        stream.write(b"tampered")
    state = home / "node"
    with pytest.raises(node_binary.NodeBinaryError, match="checksum"):
        node_launch.ensure_node(state)
    assert node_health(state) is None and processes(state) == []
    with pytest.raises(node_binary.NodeBinaryError, match="checksum"):
        node_binary.verified(prefix)


def test_swap_to_a_new_binary_keeps_the_board_and_the_socket(home, built):
    first = install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    _, token = board(state)
    post(state, token, "row before")
    old = node_launch.status(state)
    newer = home / "node-v2"
    shutil.copyfile(built, newer)
    with newer.open("ab") as stream:
        stream.write(b"\0" * 16)  # trailing bytes: a different checksum, the same program
    newer.chmod(0o700)
    second = install_runtime(newer, "b")
    done = node_launch.swap(state)
    assert done["action"] in {"swapped", "current"} or done == {
        "action": "deferred", "detail": "node replacement waits for the runtime cutover"}, done
    now = waited("the selected binary to answer", lambda: selected_node(state, second))
    assert now["pid"] != old["pid"] and now["sha256"] != old["sha256"] and now["socket"] == old["socket"]
    assert "row before" in posts(state, board(state)[1])
    assert first.is_dir()
    assert len([line for line in processes(state) if "poolhouse-node run" in line]) == 1
    assert node_launch.swap(state)["action"] == "current"



def test_swap_accepts_a_supervisor_replacement_between_initial_observations(home, built, monkeypatch):
    install_runtime(built, "a")
    state = home / "node"
    old = node_launch.ensure_node(state)
    newer = home / "node-v2"
    shutil.copyfile(built, newer)
    with newer.open("ab") as stream:
        stream.write(b"\0" * 16)
    newer.chmod(0o700)
    selected = install_runtime(newer, "b")
    now = waited("the supervisor replacement", lambda: selected_node(state, selected))
    assert now["pid"] != old["pid"]
    healthy = node_launch.node_health
    observations = iter([old])
    monkeypatch.setattr(node_launch, "node_health", lambda scope: next(observations, None) or healthy(scope))
    monkeypatch.setattr(node_launch, "_rollback_pointer", lambda *_args: pytest.fail("rolled back a healthy selected node"))
    done = node_launch.swap(state, wait_s=0.2, boundary_wait_s=5)
    assert done["action"] in {"current", "swapped"}, done
    assert selected_node(state, selected)["pid"] == now["pid"]


def test_swap_to_an_unhealthy_binary_rolls_back_to_the_old_one(home, built):
    first = install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    _, token = board(state)
    post(state, token, "row before")
    old = node_launch.status(state)
    broken, attempted = broken_node(home)
    install_runtime(broken, "c")
    done = node_launch.swap(state, wait_s=4)
    assert (done["action"] == "failed" and "runs the previous binary again" in done["detail"]) or done == {
        "action": "deferred", "detail": "node replacement waits for the runtime cutover"}, done
    now = waited("the attempted target to recover", lambda: recovered_node(state, first, attempted))
    assert now["healthy"] and now["sha256"] == old["sha256"] and now["pinned"]
    assert "row before" in posts(state, board(state)[1])


def select(prefix: Path, commit: str) -> None:
    """Select ``prefix`` as `runtime.publish` does, with the commit a starting node advertises."""
    source = Path(runtime_store.read_state()["checkout"])
    with only_one(worktreerules.cutover_lock(source), timeout=15, note="test runtime selection"):
        (runtime.directory() / "selected.json").write_text(json.dumps({"prefix": str(prefix), "commit": commit}), encoding="utf-8")


def built_node(home: Path, built: Path) -> tuple[Path, Path, dict]:
    """A running node of a selected runtime that names its commit: (state, runtime prefix, health)."""
    prefix = install_runtime(built, "a", select=False)
    select(prefix, node_binary.record_of(prefix)["commit"])
    state = home / "node"
    return state, prefix, node_launch.ensure_node(state)


def newer_build(first: Path) -> tuple[Path, str]:
    """A runtime of a newer commit whose node is byte for byte the one of ``first``: a build that changes no node binary."""
    from test_runtime_trust import commit, git

    source = Path(runtime_store.read_state()["checkout"])
    head = commit(source, "newer")
    git(source, "update-ref", "refs/remotes/origin/dev", head)
    prefix = runtime.directory() / ("b" * 40) / uuid.uuid4().hex
    prefix.mkdir(parents=True)
    node_binary.install(prefix, node_binary.location(first), commit=head)
    assert node_binary.record_of(prefix)["sha256"] == node_binary.record_of(first)["sha256"]
    return prefix, head


@pytest.fixture
def server():
    """A stand-in process, not a model server: what is checked is the lease that a server's process holds."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    yield child
    child.kill()
    child.wait()


def held_leases(state: Path, server: subprocess.Popen) -> tuple[leasetable.Table, set[str]]:
    """A branch claim and the memory and model slot of ``server``, held the way the serve broker holds them."""
    table = leasetable.Table(state)
    claim = table.acquire([{"type": "claim", "kind": "branch", "name": "work"}], leasetable.Terms(tag="claim", ttl_s=600))
    served = table.acquire([leasetable.memory(1), leasetable.slot("stand-in", context=64, parallel=1)],
                           leasetable.Terms(tag="port.1", pid=server.pid, ttl_s=600))
    assert claim["state"] == served["state"] == "held", (claim, served)
    return table, {claim["id"], served["id"]}


def still_held(table: leasetable.Table, ids: set[str], server: subprocess.Popen) -> None:
    rows = {row["id"]: row for row in table.listing()["leases"]}
    assert ids <= set(rows) and {rows[i]["state"] for i in ids} == {"held"}, rows
    assert server.pid in {rows[i]["pid"] for i in ids} and server.poll() is None
    for lease in ids:
        assert table.renew(lease, ttl_s=600)["state"] == "held"


def test_a_newer_build_with_the_same_binary_restarts_the_node_and_held_leases_and_servers_survive(home, built, server):
    state, first, old = built_node(home, built)
    table, ids = held_leases(state, server)
    second, head = newer_build(first)
    select(second, head)
    now = waited("the node to advertise the selected build", lambda: (h := node_health(state)) and h["build"] == head and h)
    assert now["pid"] != old["pid"] and now["build_seq"] == old["build_seq"] + 1
    still_held(table, ids, server)
    assert node_launch.swap(state)["action"] == "current"


def left_behind(state: Path) -> tuple[str, int]:
    """Make the selected build's order another than the one the node was started with, changing nothing a supervisor watches: a node
    that nothing else will start again. Returns the selected commit and its order."""
    said = node_health(state)
    seq = said["build_seq"] + 100
    runtime_store.write_state({"seqs": {said["build"]: seq}})
    return said["build"], seq


def test_swap_starts_a_node_left_on_an_older_build_again_and_its_supervisor_and_leases_stay(home, built, server):
    state, _, old = built_node(home, built)
    table, ids = held_leases(state, server)
    supervisor = node_supervise.running(state)["supervisor"]
    _, seq = left_behind(state)
    done = node_launch.swap(state)
    assert done["action"] == "swapped", done
    now = node_health(state)
    assert now["pid"] != old["pid"] and now["build_seq"] == seq
    assert node_supervise.running(state)["supervisor"] == supervisor
    still_held(table, ids, server)


def test_ensure_starts_a_node_left_on_an_older_build_again_when_no_build_is_needed(home, built, monkeypatch):
    from poolhouse import runtime_cli

    state, _, old = built_node(home, built)
    _, seq = left_behind(state)
    monkeypatch.setattr(runtime_cli, "_planned", lambda _: None)
    assert runtime_cli.main(["ensure", "--no-update"]) == 0
    now = node_health(state)
    assert now["pid"] != old["pid"] and now["build_seq"] == seq


def test_a_node_that_swap_starts_without_a_supervisor_gets_the_arguments_ensure_gives(home, built, monkeypatch):
    first = install_runtime(built, "a")
    state = node_launch.default_state()
    assert state == home / "node", "the machine's default state must be this test's own"
    monkeypatch.setattr(node_launch.node_pool, "network_args", lambda: ["--listen", "127.0.0.1:0"])
    node_launch.ensure_node(state)
    supervisor = node_supervise.owned(state, node_supervise.running(state), "supervisor")
    assert supervisor is not None
    supervisor.kill()
    supervisor.wait(timeout=10)
    install_runtime(variant(home, built, "node-v4", b"\2"), "f")
    done = node_launch.swap(state)
    assert done["action"] == "swapped", (done, first)
    started = node_supervise.owned(state, node_supervise.running(state), "supervisor")
    assert started is not None and "--arg=--listen" in started.cmdline()


def test_swap_replaces_a_node_whose_run_record_and_supervisor_are_gone(home, built):
    """The incident: a denied start of a later supervisor overwrote the run record, so the node that still held the state answered but no record named
    it and nothing could stop it; every swap then failed with "did not answer" while the old node ran on."""
    first = install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    run = node_supervise.running(state)
    old_pid = run["pid"]
    supervisor = node_supervise.owned(state, run, "supervisor")
    assert supervisor is not None
    supervisor.kill()
    supervisor.wait(timeout=10)
    waited("the supervisor to release its lock", lambda: not node_launch.supervised(state))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    node_supervise.write_json(state / node_supervise.RUN, {**run, "pid": gone.pid, "supervisor": gone.pid})
    assert node_health(state)["pid"] == old_pid and procscan.alive(old_pid)
    second = install_runtime(variant(home, built, "node-v5", b"\3"), "g")
    done = node_launch.swap(state, wait_s=30)
    assert done["action"] == "swapped", (done, first)
    now = selected_node(state, second)
    assert now is not None and now["pid"] != old_pid and not procscan.alive(old_pid)


def test_stop_ends_node_and_supervisor(home, built):
    install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    assert node_launch.stop_node(state)
    waited("the processes to go", lambda: processes(state) == [])
    assert node_supervise.running(state)["pid"]


def test_a_supervisor_and_its_node_end_when_their_state_folder_is_removed(home, built):
    install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    run = node_supervise.running(state)
    state.rename(home / "node-removed")   # gone from where the supervisor looks, while the node and the supervisor still hold their files
    waited("the supervisor and its node to go", lambda: not procscan.alive(run["supervisor"]) and not procscan.alive(run["pid"]), seconds=30)


def test_swap_replaces_a_supervisor_that_runs_an_older_runtime_even_when_its_node_is_current(home, built, monkeypatch):
    install_runtime(built, "a")
    state = home / "node"
    node_launch.ensure_node(state)
    before = node_supervise.running(state)
    monkeypatch.setattr(node_launch, "_older_supervisor", lambda *_args: True)
    done = node_launch.swap(state)
    assert done["action"] == "swapped", done
    after = node_supervise.running(state)
    assert after["supervisor"] != before["supervisor"] and not procscan.alive(before["supervisor"])
    assert node_health(state)["pid"] == after["pid"]


def test_ensure_replaces_an_older_runtimes_supervisor_when_no_build_is_needed(home, built, monkeypatch):
    from poolhouse import runtime_cli

    install_runtime(built, "a")
    state = node_launch.default_state()
    assert state == home / "node", "the machine's default state must be this test's own"
    monkeypatch.setattr(node_launch.node_pool, "network_args", lambda: ["--listen", "127.0.0.1:0"])
    node_launch.ensure_node(state)
    before = node_supervise.running(state)
    assert node_launch.behind(state) is False and node_launch.supervisor_behind(state) is False
    monkeypatch.setattr(node_launch, "_older_supervisor", lambda *_args: True)
    monkeypatch.setattr(runtime_cli, "_planned", lambda _: None)
    assert runtime_cli.main(["ensure", "--no-update"]) == 0
    assert node_supervise.running(state)["supervisor"] != before["supervisor"] and not procscan.alive(before["supervisor"])


def test_a_supervisor_is_older_when_it_runs_from_a_runtime_tree_that_is_not_the_selected_one(home, tmp_path):
    old = runtime.directory() / ("a" * 40) / "tree"
    new = runtime.directory() / ("b" * 40) / "tree"
    (old / "bin").mkdir(parents=True)
    new.mkdir(parents=True)
    (old / "bin" / "python").symlink_to(sys.executable)
    for tree in (old, new):   # verified after the decoy begins, which is what makes the decoy older
        (tree / runtime_age.MARK).write_text(json.dumps({"verified_at": time.time() + 60}), encoding="utf-8")
    state = tmp_path / "node"
    state.mkdir()
    decoy = subprocess.Popen([str(old / "bin" / "python"), "-c", "import time; time.sleep(120)", "-m", "poolhouse.node_launch", "supervise",
                              "--state", str(state)])
    try:
        run = {"supervisor": decoy.pid, "started_at": time.time()}
        assert waited("the decoy to look like the supervisor", lambda: node_supervise.owned(state, run, "supervisor") is not None)
        assert node_launch._older_supervisor(state, run, new) is True
        assert node_launch._older_supervisor(state, run, old) is False
        (new / runtime_age.MARK).write_text(json.dumps({"verified_at": time.time() - 60}), encoding="utf-8")
        assert node_launch._older_supervisor(state, run, new) is False, "it began after the selected runtime was verified, so it is not older"
    finally:
        decoy.kill()
        decoy.wait()


def variant(home: Path, built: Path, name: str, tail: bytes) -> Path:
    """A copy of the node with other trailing bytes: another checksum, the same program."""
    copy = home / name
    shutil.copyfile(built, copy)
    with copy.open("ab") as stream:
        stream.write(tail)
    copy.chmod(0o700)
    return copy


def test_runtime_status_line_and_ensure_move_the_node(home, built):
    from poolhouse import runtime_cli, runtime_deploy

    state = home / "node"
    assert "NOT RUNNING" in runtime_cli.node_line()
    first = install_runtime(built, "a")
    node_launch.ensure_node(state)
    line = runtime_cli.node_line()
    assert "healthy" in line and "supervised" in line and str(state / "node.sock") in line and "pid" in line
    second = install_runtime(variant(home, built, "node-v3", b"\1"), "d")
    moved = runtime_cli._with_node(runtime_deploy.Outcome("switched", "d" * 40, "selected"))
    assert moved.action == "switched"
    assert moved.detail.startswith(("selected; node swapped:", "selected; node current:")) or moved.detail == (
        "selected; node deferred: node replacement waits for the runtime cutover"), moved
    now = waited("the selected binary to answer", lambda: selected_node(state, second))
    assert now["sha256"] != node_binary.record_of(first)["sha256"]
    broken, attempted = broken_node(home)
    install_runtime(broken, "e")
    refused = runtime_cli._with_node(runtime_deploy.Outcome("switched", "e" * 40, "selected"))
    assert (refused.action == "failed" and "previous binary again" in refused.detail) or (
        refused.action == "switched" and refused.detail == "selected; node deferred: node replacement waits for the runtime cutover"), refused
    recovered = waited("the attempted target to recover", lambda: recovered_node(state, second, attempted))
    assert recovered["socket"] == now["socket"]
    assert "PINNED" in runtime_cli.node_line()


@pytest.mark.timeout(900)
def test_packaging_builds_the_node_with_its_checksum(home, built, monkeypatch):
    owner = Path(pwd.getpwuid(os.getuid()).pw_dir)
    monkeypatch.setenv("RUSTUP_HOME", str(owner / ".rustup"))
    monkeypatch.setenv("CARGO_HOME", str(owner / ".cargo"))
    monkeypatch.setenv("CARGO_TARGET_DIR", str(Path(tempfile.gettempdir()) / "poolhouse-packaging-target"))
    packaging = runpy.run_path(str(ROOT / "packaging" / "build.py"))
    made = packaging["node"](home / "dist")
    digest, name = (made.with_name(made.name + ".sha256").read_text(encoding="utf-8").split())
    assert name == made.name and digest == node_binary.sha256(made) and made.parent == home / "dist" / "node"


def test_a_runtime_whose_verification_mark_names_another_node_is_refused(home, built):
    prefix = install_runtime(built, "a", select=False)
    mark = prefix / "verified.json"
    mark.write_text(json.dumps({"node_sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(node_binary.NodeBinaryError, match="checksum"):
        node_binary.verified(prefix)
    mark.write_text(json.dumps({"node_sha256": node_binary.record_of(prefix)["sha256"]}), encoding="utf-8")
    assert node_binary.verified(prefix).is_file()
    assert node_launch.smoke(prefix)["version"]


def test_owned_launch_ledger_keeps_duplicate_nodes_visible(home, monkeypatch):
    scope = hashlib.sha256(str((home / "node").resolve()).encode()).hexdigest()
    (home / "starts.log").write_text(f"101 201 {scope}\n102 201 {scope}\n101 201 {scope}\n")
    monkeypatch.setattr(sys.modules[__name__], "_alive", lambda _: True)
    assert processes(home / "node") == ["101 poolhouse-node run", "102 poolhouse-node run", "201 node_launch supervise"]


def test_owned_supervisor_is_visible_before_first_node_exec(home, monkeypatch):
    state = home / "node"
    state.mkdir()
    (state / node_supervise.LOCK).touch()
    monkeypatch.setattr(sys.modules[__name__], "held_by", lambda _: "pid 201 node supervisor")
    monkeypatch.setattr(sys.modules[__name__], "_alive", lambda _: True)
    assert processes(state) == ["201 node_launch supervise"]


@pytest.mark.parametrize("receipt", [b"bad", b"1 2 extra", b"0 2", b"1 -2", b"1 2\n" * 1025], ids=["text", "extra", "zero", "negative", "overflow"])
def test_owned_launch_ledger_rejects_malformed_or_unbounded_data(home, receipt):
    (home / "starts.log").write_bytes(receipt)
    with pytest.raises(AssertionError):
        processes(home / "node")


def test_owned_launch_receipt_is_scoped_to_its_actual_state(home, monkeypatch):
    scope = hashlib.sha256(str((home / "other").resolve()).encode()).hexdigest()
    (home / "starts.log").write_text(f"101 201 {scope}\n")
    queried = []
    monkeypatch.setattr(sys.modules[__name__], "_alive", lambda pid: queried.append(pid) or True)
    assert processes(home / "node") == []
    assert queried == []


def test_actual_binary_checksum_is_bound_by_its_owned_exec_wrapper(home, built):
    prefix = install_runtime(built, "a")
    with (prefix / "actual-node").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(node_launch.NodeUnavailable):
        node_launch.smoke(prefix, wait_s=2)
    assert node_health(home / "node") is None and processes(home / "node") == []


@pytest.mark.parametrize("sha,pid", [("wrong-target", 17), ("selected-target", 18)])
def test_swap_completion_refuses_a_wrong_digest_or_mismatched_process(home, monkeypatch, sha, pid):
    monkeypatch.setattr(node_launch, "node_health", lambda _state: {"pid": 17})
    monkeypatch.setattr(node_supervise, "running", lambda _state: {"pid": pid, "sha256": sha})
    assert node_launch._answers_as(home / "node", "selected-target") is None
