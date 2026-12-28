"""The leftovers found running on the owner's Mac on 2026-12-20, days old, made again: the reaper the device runs itself (`poolhouse.strays.reap`)
stops each, and what only looks like one is named or left alone.

The processes are real ones of this test. One is made to look orphaned by giving the scan its real row with the parent replaced by 1, so it stays
below this test worker, which is what lets `strays.stop` signal it here (`environ_guard.only_below_this_process`); its age is the time the scan is
told. What it runs on, writes to and holds open is read from the process itself.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psutil
import pytest

from poolhouse import accountroots, daily_checks, home, leftovers, strays
from poolhouse.schedule import stale_processes

SLEEP = "import time; time.sleep(300)"
ENDED = "11111111-2222-3333-4444-555555555555"
LIVE = "66666666-7777-8888-9999-aaaaaaaaaaaa"
JOB = "s-20261208-0123abcd"
DAYS = 2 * 86400.0
HOURS = 2 * 3600.0
ELSEWHERE = Path("/usr")
"""A state folder that is not temporary, as the device's own is not, and holds no jobs; nothing is ever written there."""
SERVE = "import socket, time; s = socket.create_server(('127.0.0.1', 0)); time.sleep(300)"
LOCAL = "import socket, time; s = socket.socket(socket.AF_UNIX); s.bind('u.sock'); s.listen(); time.sleep(300)"
HOLD_FILE = "import os, time; f = open(os.environ['HELD']); time.sleep(300)"


def posix_only(test):
    """Guard one test that needs a system program, a symlink or the account's number."""
    return pytest.mark.skipif(os.name != "posix", reason="a harness's task files and these system programs are the POSIX ones")(test)


def environment(**more: str) -> dict[str, str]:
    """This test's environment without what marks a process as a test's or a session's, so each decoy is only what the test makes it."""
    out = {name: value for name, value in os.environ.items()
           if name not in (*leftovers.VARIABLES, "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "POOLHOUSE_HOME")}
    return {**out, **more}


@pytest.fixture
def children():
    started: list[subprocess.Popen] = []
    yield started
    for child in started:
        for each in strays.descendants_alive(child.pid):
            each.kill()
        child.kill()
        child.wait()


def start(children, argv: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None, **to: Path) -> subprocess.Popen:
    """A real process, its ``out`` and ``err`` written to the files named in ``to``."""
    opened = [to[name].open("ab") if name in to else subprocess.DEVNULL for name in ("out", "err")]
    child = subprocess.Popen(argv, env=environment() if env is None else env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=opened[0],
                             stderr=opened[1])
    for one in opened:
        if one is not subprocess.DEVNULL:
            one.close()
    children.append(child)
    return child


def decoy(children, *words: str, spawn: str = "", **options) -> subprocess.Popen:
    """A real process that sleeps and whose command line ends in ``words``; with ``spawn`` it first runs that line."""
    code = f"import subprocess, sys, time; {spawn}; {SLEEP}" if spawn else SLEEP
    return start(children, [sys.executable, "-c", code, *words], **options)


def below(child: subprocess.Popen) -> int:
    """The pid of the process ``child`` started, once it has."""
    deadline = time.monotonic() + 20
    while not (found := strays.descendants_alive(child.pid)) and time.monotonic() < deadline:
        time.sleep(0.05)
    return found[0].pid


def up(pid: int) -> None:
    """Wait until the process ``pid`` has its socket."""
    deadline = time.monotonic() + 20
    while not psutil.Process(pid).net_connections(kind="all") and time.monotonic() < deadline:
        time.sleep(0.05)


def removed_tree(tmp_path: Path, name: str) -> Path:
    """An agent's worktree, to be removed once the processes started in it run."""
    tree = tmp_path / "project" / ".claude" / "worktrees" / name
    tree.mkdir(parents=True)
    return tree


def adrift(*orphans: subprocess.Popen, others: tuple[subprocess.Popen, ...] = ()) -> list[strays.Row]:
    """The rows of these processes and of what they started, ``orphans`` with nothing above them."""
    lone = {child.pid for child in orphans}
    mine = lone | {child.pid for child in others} | {each.pid for child in orphans for each in strays.descendants_alive(child.pid)}
    return [(pid, 1 if pid in lone else parent, started, argv) for pid, parent, started, argv in strays.rows() if pid in mine]


def verdicts(rows: list[strays.Row], after: float) -> dict[int, strays.Stray]:
    return {each.pid: each for each in strays.scan(procs=rows, now=time.time() + after)}


def reaped(rows: list[strays.Row], after: float) -> set[int]:
    return {each.pid for each in strays.reap(procs=rows, now=time.time() + after)}


def gone(child: subprocess.Popen) -> bool:
    return child.wait(timeout=20) is not None


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """A coding harness's folders: its record of one running session (`LIVE`, this process), and each session's folder under the temporary one."""
    config = tmp_path / "harness-config"
    (config / "sessions").mkdir(parents=True)
    (config / "sessions" / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": LIVE}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path))

    def session(ident: str) -> Path:
        folder = tmp_path / f"claude-{os.getuid()}" / "-a-project" / ident
        (folder / "tasks").mkdir(parents=True, exist_ok=True)
        (folder / "scratchpad").mkdir(exist_ok=True)
        return folder

    return session


@posix_only
def test_a_process_left_writing_to_an_ended_sessions_task_file_is_stopped(harness, tmp_path, children):
    """Found live: `yes`, 13 days on a full core, in a review worktree, its stderr a task output file of a session that had ended."""
    review = tmp_path / "project-review-305"
    review.mkdir()

    def task(ident: str, name: str) -> Path:
        return harness(ident) / "tasks" / f"{name}.output"

    program = ["/bin/sleep", "300"]   # a system program: macOS shows no environment of it
    left = start(children, program, cwd=review, err=task(ENDED, "b1"))
    working = start(children, program, cwd=review, err=task(LIVE, "b2"))
    logging = start(children, program, cwd=review, out=tmp_path / "bench.log", err=task(ENDED, "b3"))
    speaking = start(children, program, cwd=review, err=task(ENDED, "b4"))
    soon = time.time() + DAYS
    os.utime(task(ENDED, "b4"), (soon, soon))   # written just before the look
    serving = start(children, [sys.executable, "-c", f"import socket; s = socket.create_server(('127.0.0.1', 0)); print('up', flush=True); {SLEEP}"],
                    cwd=review, err=task(ENDED, "b5"), out=task(ENDED, "b5out"))
    host = decoy(children, "-m", "poolhouse.cli.daemon", env=environment(POOLHOUSE_HOME=str(ELSEWHERE)), err=task(ENDED, "b6"))
    deadline = time.monotonic() + 20
    while b"up" not in task(ENDED, "b5out").read_bytes() and time.monotonic() < deadline:
        time.sleep(0.05)
    os.utime(task(ENDED, "b5out"))
    rows = adrift(left, working, logging, speaking, serving, host)

    found = verdicts(rows, DAYS)
    assert found[left.pid].safe and "has ended" in found[left.pid].why, found[left.pid]
    assert working.pid not in found and host.pid not in found, "a live session's task and a process on real state are nobody's leftover"
    for child, why in ((logging, "bench.log"), (speaking, "written"), (serving, "listens")):
        assert not found[child.pid].safe and why in found[child.pid].why, found[child.pid]
    assert not any(each.safe for each in verdicts(rows, 60.0).values()), "nothing is stopped young"
    assert reaped(rows, DAYS) == {left.pid} and gone(left)
    assert all(child.poll() is None for child in (working, logging, speaking, serving, host))


@posix_only
def test_no_session_is_taken_for_ended_when_the_harness_keeps_no_record_to_say_so(harness, tmp_path, children):
    task = harness(ENDED) / "tasks" / "b1.output"
    left = start(children, ["/bin/sleep", "300"], err=task)
    rows = adrift(left)
    assert verdicts(rows, DAYS)[left.pid].safe
    usual = home.user_home() / ".claude" / "sessions"
    usual.mkdir(parents=True)
    (usual / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": ENDED}))
    assert left.pid not in verdicts(rows, DAYS), "a session the usual folder records runs, whatever folder the looking process has"
    shutil.rmtree(usual)
    shutil.rmtree(tmp_path / "harness-config" / "sessions")
    assert not any(each.safe for each in verdicts(rows, DAYS).values()) and reaped(rows, DAYS) == set() and left.poll() is None


@posix_only
def test_an_abandoned_supervisor_and_its_node_on_temporary_state_are_stopped_unless_something_uses_that_state(tmp_path, children):
    """Found live: supervisors with no parent and no `--parent-pid`, with their nodes, 4 to 9 days on pytest's temporary folders."""
    def leaked(name: str) -> subprocess.Popen:
        where = tmp_path / name
        (where / "node").mkdir(parents=True)
        (where / "run").write_text(SLEEP)
        (where / "poolhouse-node").symlink_to(sys.executable)
        node = [str(where / "poolhouse-node"), "run", "--state", str(where / "node")]
        return decoy(children, "-m", "poolhouse.node_launch", "supervise", "--state", str(where / "node"), "--arg=--presence", "--arg=auto",
                     spawn=f"subprocess.Popen({node!r}, cwd={str(where)!r})")

    abandoned, used = leaked("abandoned"), leaked("used")
    nodes = {below(abandoned), below(used)}
    user = decoy(children, env=environment(POOLHOUSE_HOME=str(tmp_path / "used")))
    rows = adrift(abandoned, used, others=(user,))
    [node] = [pid for pid, parent, _started, _argv in rows if pid in nodes and parent == abandoned.pid]

    early = verdicts(rows, HOURS)
    assert not early[abandoned.pid].safe, "temporary state alone is not enough before a day"
    found = verdicts(rows, DAYS)
    assert found[abandoned.pid].safe and found[node].safe, (found[abandoned.pid], found.get(node))
    assert not found[used.pid].safe and str(user.pid) in found[used.pid].why, found[used.pid]
    assert reaped(rows, DAYS) == {abandoned.pid, node} and gone(abandoned)
    assert used.poll() is None and user.poll() is None


@posix_only
def test_a_job_holder_and_a_broker_left_on_an_ended_sessions_scratch_home_are_stopped(harness, children):
    """Found live: `schedule hold` and `serve.cli broker`, 12 days on a temporary home under an ended session's scratchpad."""
    def left(ident: str, name: str = "home1", spawn: str = "") -> tuple[subprocess.Popen, subprocess.Popen]:
        scratch = harness(ident) / "scratchpad" / name
        job = scratch / ".poolhouse" / "schedule" / JOB
        job.mkdir(parents=True)
        for each in ("job.json", "schedule.json"):
            (job / each).write_text("{}")
        env = environment(HOME=str(scratch))
        return (decoy(children, "-m", "poolhouse.schedule.cli", "hold", JOB, spawn=spawn, env=env, cwd=scratch, out=scratch / "hold.log"),
                decoy(children, "-m", "poolhouse.serve.cli", "broker", env=env, cwd=scratch, out=scratch / "broker.log"))

    hold, broker = left(ENDED)
    mine, serving = left(LIVE)
    step_log = harness(ENDED) / "scratchpad" / "step.log"
    running = f"subprocess.Popen([sys.executable, '-c', {SLEEP!r}], stdout=open({str(step_log)!r}, 'w'))"
    measuring, beside = left(ENDED, "home2", running)
    step = below(measuring)
    soon = time.time() + DAYS
    os.utime(step_log, (soon, soon))   # its step wrote just before the look
    rows = adrift(hold, broker, mine, serving, measuring, beside)
    found = verdicts(rows, DAYS)
    assert not found[measuring.pid].safe and "is at work" in found[measuring.pid].why and step not in found, found[measuring.pid]
    assert not found[beside.pid].safe and "in use by" in found[beside.pid].why, "what a step at work runs on stays"
    assert found[hold.pid].safe and found[broker.pid].safe, found
    assert not found[mine.pid].safe and not found[serving.pid].safe and "session" in found[mine.pid].why
    assert reaped(rows, DAYS) == {hold.pid, broker.pid} and gone(hold) and gone(broker)
    assert all(child.poll() is None for child in (mine, serving, measuring, beside))


@posix_only
def test_a_job_holder_whose_job_has_no_record_is_stopped_and_one_with_its_record_or_at_work_is_not(tmp_path, children):
    """Found live: `schedule hold` processes of the device's own state, 7 days, whose jobs' `schedule.json` no longer existed."""
    assert not strays.is_temporary(ELSEWHERE)
    kept_home = tmp_path / "kept"
    job = kept_home / "schedule" / JOB
    job.mkdir(parents=True)
    for name in ("job.json", "schedule.json"):
        (job / name).write_text("{}")
    words = ("-m", "poolhouse.schedule.cli", "hold", JOB)
    orphan = decoy(children, *words, env=environment(POOLHOUSE_HOME=str(ELSEWHERE)))
    kept = decoy(children, *words, env=environment(POOLHOUSE_HOME=str(kept_home)))
    busy = decoy(children, *words, env=environment(POOLHOUSE_HOME=str(ELSEWHERE)),
                 spawn=f"subprocess.Popen([sys.executable, '-c', {SLEEP!r}])")
    step = below(busy)
    unmounted = decoy(children, *words, env=environment(POOLHOUSE_HOME=str(ELSEWHERE / "no-such-volume")))
    rows = adrift(orphan, kept, busy, unmounted)
    found = verdicts(rows, HOURS)
    assert unmounted.pid not in found, "a state folder that is not there says nothing of the jobs in it"
    assert found[orphan.pid].safe and "no record" in found[orphan.pid].why, found[orphan.pid]
    assert kept.pid not in found and step not in found
    assert not found[busy.pid].safe and "still runs" in found[busy.pid].why
    assert reaped(rows, HOURS) == {orphan.pid} and gone(orphan)
    assert kept.poll() is None and busy.poll() is None and unmounted.poll() is None


@posix_only
def test_a_process_left_in_a_worktree_that_was_removed_is_stopped(tmp_path, children):
    trees = tmp_path / "project" / ".claude" / "worktrees"
    for name in ("agent-gone", "agent-here"):
        (trees / name).mkdir(parents=True)
    left = start(children, ["/bin/sleep", "300"], cwd=trees / "agent-gone")
    logged = start(children, ["/bin/sleep", "300"], cwd=trees / "agent-gone", out=tmp_path / "run.log")
    present = start(children, ["/bin/sleep", "300"], cwd=trees / "agent-here")
    shutil.rmtree(trees / "agent-gone")
    rows = adrift(left, logged, present)
    found = verdicts(rows, HOURS)
    assert found[left.pid].safe and "was removed" in found[left.pid].why, found
    assert not found[logged.pid].safe and present.pid not in found
    assert reaped(rows, HOURS) == {left.pid} and gone(left)
    assert logged.poll() is None and present.poll() is None


def test_a_process_a_test_started_and_nothing_ended_is_stopped_after_a_day(tmp_path, children):
    env = environment(PYTEST_CURRENT_TEST="tests/test_x.py::test_y (call)")
    left = decoy(children, env=env)
    writing = decoy(children, env=env, out=tmp_path / "out.log")
    plain = decoy(children)
    soon = time.time() + DAYS
    os.utime(tmp_path / "out.log", (soon, soon))
    rows = adrift(left, writing, plain)
    assert not any(each.safe for each in verdicts(rows, HOURS).values())
    found = verdicts(rows, DAYS)
    assert found[left.pid].safe and "a test started it" in found[left.pid].why, found
    assert not found[writing.pid].safe and plain.pid not in found, "old and nothing more is no reason"
    assert reaped(rows, DAYS) == {left.pid} and gone(left)
    assert writing.poll() is None and plain.poll() is None


def test_what_the_reaper_stops_is_recorded_where_the_daily_check_shows_it(tmp_path, children):
    env = environment(PYTEST_CURRENT_TEST="tests/test_x.py::test_y (call)", TOKEN_IN_ENV="hidden")
    left = decoy(children, "--token", "not-to-be-written-down", env=env)
    rows = adrift(left)
    assert reaped(rows, DAYS) == {left.pid}
    [row] = daily_checks.reaped()
    assert row["pid"] == left.pid and "a test started it" in row["why"] and row["program"] and row["at"]
    assert "not-to-be-written-down" not in json.dumps(daily_checks.reaped()), "a command line may carry a credential"
    state, why = stale_processes.check(scan=lambda: [], listed=lambda: [(1, 0, 0.0, ("init",))])
    assert state == "ok" and f"pid {left.pid}" in why and "stopped 1 leftover" in why


def test_the_devices_host_reaps_on_a_schedule_and_the_host_of_a_test_or_of_temporary_state_never_does(monkeypatch):
    ran: list[int] = []
    assert strays.host_refusal(), "this is a test run"
    strays.keep(run=lambda: ran.append(1) or [], first=0.0, every=0.01, rounds=3).join(10)
    assert ran == []
    strays.keep(run=lambda: ran.append(1) or [], refused=lambda: "", first=0.0, every=0.01, rounds=3).join(10)
    assert len(ran) == 3
    monkeypatch.setattr(accountroots, "under_test", lambda: False)
    for name in leftovers.VARIABLES:
        monkeypatch.delenv(name, raising=False)
    assert "temporary" in strays.host_refusal()
    monkeypatch.setenv("POOLHOUSE_HOME", str(ELSEWHERE))
    assert strays.host_refusal() == ""


@posix_only
def test_an_orphan_that_started_something_kept_is_only_named_with_all_of_it(harness, tmp_path, children):
    """Each sparing rule is read for what an orphan started as for the orphan: a server, a file of its own, a running coding session."""
    tree = removed_tree(tmp_path, "agent-gone")
    held = tmp_path / "results.db"
    held.write_text("x")
    os.utime(held, (time.time() - DAYS, time.time() - DAYS))

    def wrapper(code: str, **options) -> tuple[subprocess.Popen, int]:
        root = decoy(children, spawn=f"subprocess.Popen([sys.executable, '-c', {code!r}])", **options)
        return root, below(root)

    server, serving = wrapper(SERVE, cwd=tree)
    job, holding = wrapper(HOLD_FILE, cwd=tree, env=environment(HELD=str(held)))
    shell, pane = wrapper(SLEEP, cwd=tree)
    said = harness(ENDED) / "tasks" / "b1.output"
    task, child = wrapper(SERVE, err=said)
    os.utime(said, (time.time() - DAYS, time.time() - DAYS))
    plain, idle = wrapper(SLEEP, cwd=tree)
    local = start(children, [sys.executable, "-c", LOCAL], cwd=tree)   # a tmux server listens on such a socket
    record = tmp_path / "harness-config" / "sessions" / f"{pane}.json"
    record.write_text(json.dumps({"pid": pane, "sessionId": str(uuid.uuid4())}))
    for pid in (serving, child, local.pid):
        up(pid)
    deadline = time.monotonic() + 20
    while not psutil.Process(holding).open_files() and time.monotonic() < deadline:
        time.sleep(0.05)
    shutil.rmtree(tree)
    rows = adrift(server, job, shell, task, plain, local)
    found = verdicts(rows, HOURS)
    for root, started, why in ((server, serving, "listens"), (job, holding, "results.db"), (shell, pane, "coding session"),
                               (task, child, "listens")):
        assert not found[root.pid].safe and why in found[root.pid].why, found[root.pid]
        assert started not in found or not found[started].safe
    assert not found[local.pid].safe and "listens" in found[local.pid].why, found[local.pid]
    assert reaped(rows, HOURS) == {plain.pid, idle} and gone(plain)
    assert all(each.poll() is None for each in (server, job, shell, task, local))


@posix_only
def test_a_scratchpad_is_never_taken_for_an_ended_sessions_captured_output(harness, tmp_path, children):
    """The harness also makes scratchpads that name no session, and a run that logs into one was redirected there by whoever started it."""
    short = tmp_path / f"claude-{os.getuid()}" / "s" / "318416524440" / "scratchpad"
    state = short / "exp" / ".poolhouse"
    state.mkdir(parents=True)
    broker = decoy(children, "-m", "poolhouse.serve.cli", "broker", env=environment(POOLHOUSE_HOME=str(state)))
    unknown = start(children, ["/bin/sleep", "300"], out=short / "run.log")
    logging = start(children, ["/bin/sleep", "300"], out=harness(ENDED) / "scratchpad" / "bench.log")
    rows = adrift(broker, unknown, logging)
    found = verdicts(rows, DAYS)
    for each in (broker, unknown):
        assert not found[each.pid].safe and "session" in found[each.pid].why, found[each.pid]
    assert not found[logging.pid].safe and "bench.log" in found[logging.pid].why, found[logging.pid]
    assert "task file" not in found[logging.pid].why
    assert reaped(rows, DAYS) == set() and all(each.poll() is None for each in (broker, unknown, logging))


@posix_only
def test_a_server_somebody_started_on_temporary_state_is_only_named(tmp_path, children):
    """A host with a client, and a node with no supervisor that listens or writes its log, are somebody's; a test's own server is not."""
    client = "import socket; s = socket.create_server(('127.0.0.1', 0)); c = socket.create_connection(s.getsockname()); a = s.accept()[0]"
    (tmp_path / "host").mkdir()
    host = decoy(children, "-m", "poolhouse.cli.daemon", spawn=client, env=environment(POOLHOUSE_HOME=str(tmp_path / "host")))

    def node(name: str, code: str, *, by_hand: bool = True, **to: Path) -> subprocess.Popen:
        where = tmp_path / name
        (where / "node").mkdir(parents=True)
        (where / "run").write_text(code)
        (where / "poolhouse-node").symlink_to(sys.executable)
        program, state = ("./poolhouse-node", "node") if by_hand else (str(where / "poolhouse-node"), str(where / "node"))
        return start(children, [program, "run", "--state", state], cwd=where, **to)

    listening = node("listening", SERVE)
    writing = node("writing", "import time\nwhile True:\n    print('serving', flush=True)\n    time.sleep(0.2)\n", out=tmp_path / "node.log")
    quiet = node("quiet", SLEEP)
    tested = node("tested", SERVE, by_hand=False)
    for each in (host, listening, tested):
        up(each.pid)
    deadline = time.monotonic() + 20
    while not (tmp_path / "node.log").stat().st_size and time.monotonic() < deadline:
        time.sleep(0.05)
    nodes = adrift(listening, writing, quiet, tested)
    found = verdicts(nodes, 3660.0)
    assert not found[listening.pid].safe and "listens" in found[listening.pid].why, found[listening.pid]
    assert not found[writing.pid].safe and "written" in found[writing.pid].why, found[writing.pid]
    hosted = verdicts(adrift(host), 25 * 3600.0)[host.pid]
    assert not hosted.safe and "client" in hosted.why, hosted
    assert reaped(nodes, 3660.0) == {quiet.pid, tested.pid} and reaped(adrift(host), 25 * 3600.0) == set()
    assert all(each.poll() is None for each in (host, listening, writing))


@posix_only
def test_what_a_running_harness_started_or_has_a_connection_open_is_only_named(tmp_path, children):
    tree = removed_tree(tmp_path, "agent-gone")
    done = subprocess.Popen([sys.executable, "-c", ""])
    done.wait()
    owned = decoy(children, cwd=tree, env=environment(CLAUDE_PID=str(os.getpid())))
    over = decoy(children, cwd=tree, env=environment(CLAUDE_PID=str(done.pid)))
    with socket.create_server(("127.0.0.1", 0)) as server:
        talking = decoy(children, spawn="import os, socket; c = socket.create_connection(('127.0.0.1', int(os.environ['PORT'])))",
                        cwd=tree, env=environment(PORT=str(server.getsockname()[1])))
        connection, _from = server.accept()
        shutil.rmtree(tree)
        rows = adrift(owned, over, talking)
        found = verdicts(rows, HOURS)
        assert not found[owned.pid].safe and str(os.getpid()) in found[owned.pid].why, found[owned.pid]
        assert not found[talking.pid].safe and "connection" in found[talking.pid].why, found[talking.pid]
        assert reaped(rows, HOURS) == {over.pid} and gone(over)
        assert owned.poll() is None and talking.poll() is None
        connection.close()


@posix_only
def test_the_accounts_own_session_records_count_whatever_home_the_looking_process_has(harness, tmp_path, monkeypatch, children):
    account = tmp_path / "account"
    (account / ".claude" / "sessions").mkdir(parents=True)
    (account / ".claude" / "sessions" / f"{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": ENDED}))
    left = start(children, ["/bin/sleep", "300"], err=harness(ENDED) / "tasks" / "b1.output")
    rows = adrift(left)
    monkeypatch.setattr(accountroots, "account_roots", lambda: (account / ".poolhouse", account / ".cache" / "poolhouse"))
    monkeypatch.setattr(accountroots, "under_test", lambda: False)
    assert left.pid not in verdicts(rows, DAYS), "the account records that session as running"


def grandchild(root: subprocess.Popen) -> tuple[int, int]:
    """The pids of what ``root`` started and of what that started, once both run."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        for child in psutil.Process(root.pid).children():
            if below := child.children():
                return child.pid, below[0].pid
        time.sleep(0.05)
    raise AssertionError("the processes did not start")


@posix_only
def test_an_orphan_with_a_process_whose_command_line_cannot_be_read_below_it_is_only_named(tmp_path, monkeypatch, children):
    """`screen` starts its job through root's `login`, whose command line no other account can read, so no listing has it or finds the job."""
    bare = f"subprocess.Popen([sys.executable, '-c', {SLEEP!r}], env={{'PATH': '/usr/bin:/bin'}}, cwd='/')"
    middle = f"import subprocess, sys, time; {bare}; time.sleep(300)"
    start_middle = f"subprocess.Popen([sys.executable, '-c', {middle!r}])"
    tree = removed_tree(tmp_path, "agent-gone")
    screen = decoy(children, spawn=start_middle, cwd=tree)
    state = tmp_path / "state"
    state.mkdir()
    on_state = environment(POOLHOUSE_HOME=str(state))
    broker = decoy(children, "-m", "poolhouse.serve.cli", "broker", spawn=start_middle, env=on_state)
    holder = decoy(children, "-m", "poolhouse.cli.daemon", env=on_state)
    unread = {grandchild(screen)[0], grandchild(broker)[0]}
    shutil.rmtree(tree)
    readable = psutil.Process.cmdline

    def cmdline(process):
        if process.pid in unread:
            raise psutil.AccessDenied(process.pid)
        return readable(process)

    monkeypatch.setattr(psutil.Process, "cmdline", cmdline)
    rows = adrift(screen, broker, holder)
    assert not unread & {row[0] for row in rows}, "the listing leaves out what cannot be read"
    found = verdicts(rows, DAYS)
    for each in (screen, broker):
        assert not found[each.pid].safe and "cannot be read" in found[each.pid].why, found[each.pid]
    assert not found[holder.pid].safe and str(broker.pid) in found[holder.pid].why, "state such a tree is on is in use"
    assert reaped(rows, DAYS) == set() and all(each.poll() is None for each in (screen, broker, holder))


@posix_only
def test_a_program_waiting_on_a_local_socket_it_connected_to_is_only_named(tmp_path, children):
    """macOS shows no address and no state of the connecting end of a local socket: a docker, database or local-server wait."""
    served = "import socket, time; s = socket.socket(socket.AF_UNIX); s.bind('u.sock'); s.listen(); a = s.accept(); time.sleep(300)"
    server = start(children, [sys.executable, "-c", served], cwd=tmp_path)
    up(server.pid)
    tree = removed_tree(tmp_path, "agent-gone")
    connect = ("import os, socket; os.chdir(os.environ['SERVED']); c = socket.socket(socket.AF_UNIX); c.connect('u.sock'); "
               "os.chdir(os.environ['TREE'])")
    client = decoy(children, spawn=connect, cwd=tree, env=environment(SERVED=str(tmp_path), TREE=str(tree)))
    deadline = time.monotonic() + 20
    while (not psutil.Process(client.pid).net_connections(kind="unix") or psutil.Process(client.pid).cwd() != os.path.realpath(tree)) \
            and time.monotonic() < deadline:
        time.sleep(0.05)
    shutil.rmtree(tree)
    rows = adrift(client)
    found = verdicts(rows, HOURS)
    assert not found[client.pid].safe and "connection" in found[client.pid].why, found[client.pid]
    assert reaped(rows, HOURS) == set() and client.poll() is None


def test_an_argument_that_names_a_pytest_folder_sets_no_sparing_rule_aside(tmp_path, children):
    """A live session's server that serves a test's artifacts is not a test's: only its environment, or a program of Poolhouse's, says so."""
    serving = start(children, [sys.executable, "-c", SERVE, str(tmp_path)])
    owned = decoy(children, str(tmp_path), env=environment(CLAUDE_PID=str(os.getpid())))
    up(serving.pid)
    rows = adrift(serving, owned)
    found = verdicts(rows, DAYS)
    assert not found[serving.pid].safe and "listens" in found[serving.pid].why, found[serving.pid]
    assert not found[owned.pid].safe and str(os.getpid()) in found[owned.pid].why, found[owned.pid]
    assert reaped(rows, DAYS) == set() and serving.poll() is None and owned.poll() is None


@posix_only
def test_a_listening_broker_on_temporary_state_nothing_uses_is_stopped_unless_somebody_is_connected(tmp_path, children):
    """Found live: `serve.cli broker` 12 days on a temporary home. A real one listens, so it is stopped as a test's server is."""
    source = str(Path(__file__).resolve().parents[1] / "src")

    def broker(name: str) -> tuple[subprocess.Popen, int]:
        state = tmp_path / name
        child = start(children, [sys.executable, "-m", "poolhouse.serve.cli", "broker", "--quit-after", "120"], cwd=tmp_path,
                      env=environment(POOLHOUSE_HOME=str(state), PYTHONPATH=source), out=tmp_path / f"{name}.log")
        record, deadline = state / "broker.json", time.monotonic() + 60
        while time.monotonic() < deadline and child.poll() is None:
            if record.is_file() and record.stat().st_size and (said := json.loads(record.read_text()))["pid"] == child.pid:
                return child, said["port"]
            time.sleep(0.1)
        raise AssertionError((tmp_path / f"{name}.log").read_text())

    idle, _port = broker("idle")
    used, port = broker("used")
    for each in ("held", "host"):
        (tmp_path / each / "schedule" / JOB).mkdir(parents=True)
        for name in ("job.json", "schedule.json"):
            (tmp_path / each / "schedule" / JOB / name).write_text("{}")
    listen = "s = __import__('socket').create_server(('127.0.0.1', 0))"
    started = f"subprocess.Popen([sys.executable, '-c', {SERVE!r}, '-m', 'poolhouse.serve.cli', 'broker'])"
    holder = decoy(children, "-m", "poolhouse.schedule.cli", "hold", JOB, spawn=started, env=environment(POOLHOUSE_HOME=str(tmp_path / "held")))
    spawned = below(holder)
    host = decoy(children, "-m", "poolhouse.cli.daemon", spawn=listen, env=environment(POOLHOUSE_HOME=str(tmp_path / "host")))

    node = tmp_path / "leaked"
    (node / "node").mkdir(parents=True)
    (node / "run").write_text(SERVE)
    (node / "poolhouse-node").symlink_to(sys.executable)
    words = [str(node / "poolhouse-node"), "run", "--state", str(node / "node")]
    supervisor = decoy(children, "-m", "poolhouse.node_launch", "supervise", "--state", str(node / "node"),
                       spawn=f"subprocess.Popen({words!r}, cwd={str(node)!r})")
    served = below(supervisor)
    for pid in (spawned, host.pid, served):
        up(pid)

    with socket.create_connection(("127.0.0.1", port)):
        deadline = time.monotonic() + 20
        while not any(each.status == psutil.CONN_ESTABLISHED for each in psutil.Process(used.pid).net_connections(kind="tcp")):
            assert time.monotonic() < deadline, "the broker took no connection"
            time.sleep(0.05)
        rows = adrift(idle, used, holder, host, supervisor)
        found = verdicts(rows, DAYS)
        assert found[idle.pid].safe, found[idle.pid]
        assert not found[used.pid].safe and "client" in found[used.pid].why, found[used.pid]
        assert not found[host.pid].safe and "listens" in found[host.pid].why, "only a broker and a test's server listen for nobody"
        assert reaped(rows, DAYS) == {idle.pid, holder.pid, spawned, supervisor.pid, served} and gone(idle) and gone(holder)
        assert used.poll() is None and host.poll() is None
