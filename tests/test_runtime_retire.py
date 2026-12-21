"""`poolhouse runtime ensure` retires what still runs on an older runtime, and removes the runtimes no process uses (`poolhouse.runtime_retire`),
and has the broker that runs older code hand over (`runtime_cli._with_broker`, on the answer `runtime_age.is_older` gives of a process)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse import (
    runtime,
    runtime_age,
    runtime_cli,
    runtime_deploy,
    runtime_host,
    runtime_retire,
    runtime_store,
    strays,
)
from poolhouse.serve import broker_wire

SLEEP = "import time; time.sleep(300)"


def tree(commit: str, verified_at: float) -> Path:
    """A runtime tree this tool made, verified at ``verified_at``, whose interpreter is a link to this one."""
    prefix = runtime.directory() / (commit * 40) / "tree"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "python").symlink_to(sys.executable)
    runtime_store.mark_created(prefix, "test", "ensure")
    (prefix / runtime_age.MARK).write_text(f'{{"verified_at": {verified_at}, "commit": "{commit * 40}", "version": "1", "identity": "x"}}')
    return prefix


def start(prefix: Path, *words: str) -> subprocess.Popen:
    return subprocess.Popen([str(prefix / "bin" / "python"), "-c", SLEEP, *words], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def free_port() -> int:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return taken.getsockname()[1]


def ours(*children: subprocess.Popen) -> list[strays.Row]:
    """The process-list rows of these children and what they started, and nothing else: a test retires nothing else on the machine."""
    mine = {child.pid for child in children} | {each.pid for child in children for each in strays.descendants_alive(child.pid)}
    return [row for row in strays.rows() if row[0] in mine]


def working(prefix: Path) -> subprocess.Popen:
    """A process of the runtime ``prefix`` that is part of work in progress: it has a live child of its own."""
    run = subprocess.Popen([str(prefix / "bin" / "python"), "-c", f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {SLEEP!r}]); {SLEEP}"])
    deadline = time.monotonic() + 20
    while not strays.descendants_alive(run.pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return run


@pytest.fixture
def children():
    started: list[subprocess.Popen] = []
    yield started
    for child in started:
        for each in strays.descendants_alive(child.pid):
            each.kill()
        child.kill()
        child.wait()


def test_retiring_leaves_the_host_to_move_itself_stops_a_tests_leftover_and_lets_work_end(children, tmp_path, monkeypatch):
    restarted = []   # a restart cuts what the host serves and answers; only the host knows when nothing is in the way
    monkeypatch.setattr(runtime_host, "restart",
                        lambda *args, **options: restarted.append(args) or runtime_host.Outcome("restarting", detail="asked"))
    old, new = tree("a", time.time() - 5000), tree("b", time.time() - 10)
    port = free_port()
    host = start(old, "-m", "poolhouse.cli.daemon", "--port", str(port))
    run = working(old)
    owner = subprocess.Popen([sys.executable, "-c", "pass"])
    owner.wait()
    state = tmp_path / "node"
    state.mkdir()
    leaked = start(old, "-m", "poolhouse.node_launch", "supervise", "--state", str(state), "--parent-pid", str(owner.pid))
    children += [host, run, leaked]
    # the host and the work began long before the selected runtime was verified, as the process list would say of a day-old process
    listed = [(pid, parent, started - 1000 if pid != leaked.pid else started, argv) for pid, parent, started, argv in ours(host, run, leaked)]
    said = runtime_retire.retire(new, procs=listed)
    assert restarted == [], "retiring restarted the host"
    assert any(line.startswith(f"host {host.pid} on port {port} runs on the older runtime and moves itself") for line in said), said
    assert any(f"pid {run.pid} runs on the older runtime and ends with its work" in line for line in said), said
    assert any(line.startswith(f"stopped pid {leaked.pid}:") for line in said), said
    assert leaked.wait(timeout=15) is not None
    assert host.poll() is None and run.poll() is None   # a service is replaced by its own control and work ends by itself: neither is killed here


def test_runtimes_no_process_uses_are_removed_and_the_one_a_process_uses_stays(children):
    now = time.time()
    trees = [tree(name, now - 1000 * (7 - n)) for n, name in enumerate("abcdef")]
    selected = tree("9", now - 10)
    held = start(trees[0], "-m", "poolhouse.something")
    children.append(held)
    said = runtime_retire.retire(selected, procs=ours(held))
    assert sorted(each.parent.name[0] for each in runtime_store.trees()) == sorted("aef9"), [str(each) for each in runtime_store.trees()]
    assert any(line.startswith("removed 3 runtime(s) no process uses") for line in said), said


def test_ensure_reports_what_it_retired(monkeypatch):
    monkeypatch.setattr(runtime, "selection_prefix", lambda: Path("/nonexistent/prefix"))
    monkeypatch.setattr(runtime_retire, "retire", lambda prefix: [f"retired for {prefix.name}"])
    outcome = runtime_cli._with_retired(runtime_deploy.Outcome("switched", "c" * 40, "built"))
    assert outcome.detail == "built; retired for prefix" and outcome.action == "switched"
    monkeypatch.setattr(runtime_retire, "retire", lambda prefix: (_ for _ in ()).throw(OSError("no process list")))
    assert "older processes not retired: no process list" in runtime_cli._with_retired(runtime_deploy.Outcome("switched", "c" * 40, "")).detail


def test_the_process_list_of_this_machine_is_readable_for_a_retirement():
    assert strays.rows(), "no process could be listed"
    assert os.getpid() not in {row[0] for row in strays.rows()}


@pytest.fixture
def selected(tmp_path, monkeypatch):
    """A runtime selection in an isolated runtimes directory, whose prefix is verified when the test says; the verification time is the only
    thing chosen, the processes are real."""
    root = tmp_path / "runtimes"
    root.mkdir()
    monkeypatch.setattr(runtime, "directory", lambda: root)
    prefix = root / ("c" * 40) / "prefix"
    prefix.mkdir(parents=True)
    (root / "selected.json").write_text(json.dumps({"prefix": str(prefix)}), encoding="utf-8")

    def verified(at: float) -> Path:
        (prefix / runtime_age.MARK).write_text(json.dumps({"verified_at": at}), encoding="utf-8")
        return prefix

    return verified


def elsewhere(prefix: Path) -> Path:
    """Another runtime's tree beside ``prefix``, whose interpreter is a link to this one."""
    other = prefix.parent.parent / ("d" * 40) / "tree"
    (other / "bin").mkdir(parents=True)
    (other / "bin" / "python").symlink_to(sys.executable)
    return other


def test_a_process_of_another_runtime_knows_it_began_before_the_selected_one(selected, children):
    prefix = selected(time.time() + 600)
    child = start(elsewhere(prefix))
    children.append(child)
    assert runtime_age.is_older(child.pid)
    assert not runtime_age.is_older(), "this process runs from the source checkout, which is no runtime's tree"


def test_a_process_is_not_older_than_a_runtime_verified_before_it_began(selected, children):
    child = start(elsewhere(selected(time.time() - 3600)))
    children.append(child)
    assert not runtime_age.is_older(child.pid)


def test_a_process_running_from_the_selected_runtime_is_not_older(selected, children):
    prefix = selected(time.time() + 600)
    (prefix / "bin").mkdir()
    (prefix / "bin" / "python").symlink_to(sys.executable)
    child = start(prefix)
    children.append(child)
    assert not runtime_age.is_older(child.pid)


def test_nothing_is_older_when_no_runtime_is_selected_it_was_never_verified_or_the_process_is_gone(tmp_path, monkeypatch, selected, children):
    prefix = selected(time.time() + 600)
    child = start(elsewhere(prefix))
    children.append(child)
    assert not runtime_age.is_older(2**22 + 1)   # no such process
    selected(0.0)
    assert not runtime_age.is_older(child.pid)   # never verified
    monkeypatch.setattr(runtime, "directory", lambda: tmp_path / "none")
    assert not runtime_age.is_older(child.pid)   # nothing selected


@pytest.mark.parametrize(("answer", "said"), [("gone", "broker replaced"), ("busy", "replaced when that work ends"), ("current", ""), ("no broker", "")])
def test_ensure_says_what_became_of_the_broker_that_runs_older_code(monkeypatch, answer, said):
    monkeypatch.setattr(broker_wire, "replace_stale", lambda: answer)
    outcome = runtime_cli._with_broker(runtime_deploy.Outcome("switched", "a" * 40, "selected"))
    assert outcome.action == "switched" and outcome.detail.startswith("selected")
    assert said in outcome.detail and (bool(said) == (outcome.detail != "selected"))


def test_ensure_does_not_fail_because_the_broker_cannot_be_reached(monkeypatch):
    def refused() -> str:
        raise broker_wire.BrokerError("access denied")

    monkeypatch.setattr(broker_wire, "replace_stale", refused)
    outcome = runtime_cli._with_broker(runtime_deploy.Outcome("switched", "a" * 40, ""))
    assert outcome.action == "switched" and "access denied" in outcome.detail
