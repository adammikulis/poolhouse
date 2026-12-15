"""The backlog runner's own model server against the real `serve.public.up` and broker: a broker daemon, a holder process for every hold and the
records they keep, so every id the runner compares is one those wrote. The runner knows its own ask and server, and keeps neither from anybody.
The model server is the test's canned plumbing stand-in, which loads and runs no model; no job is run."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import socket
import subprocess
import sys
import time
import types
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from backlog_kit import project, spec
from machine_guard import stop_started
from test_backlog_run import release

from poolhouse import backlog_keep, backlog_ledger, backlog_run, limits
from poolhouse.serve import broker_wire, holding, ops, public
from poolhouse.serve.process import kill_process_tree
from poolhouse.testing.canned import canned_binary
from tests.model_pins import pinned

pytest_plugins = ["serve_node"]
pytestmark = pytest.mark.usefixtures("serve_leases", "named_context")
SRC = str(Path(__file__).resolve().parent.parent / "src")
MIB = 1024 * 1024
CONTEXT = 262_144
"""The window the job model is asked for in: room for a job's session."""

DAEMON = """
import poolhouse.serve.unmanaged as unmanaged
from poolhouse.serve import broker, broker_wire
unmanaged.every_server = lambda: []
made = broker.Broker.__init__


def init(self, *args, **kwargs):
    made(self, *args, **kwargs)
    self.scan = lambda: []


broker.Broker.__init__ = init
broker_wire.serve()
"""


def until(found: Callable[[], object], what: str, seconds: float = 30.0) -> object:
    deadline = time.monotonic() + seconds
    while not (got := found()):
        assert time.monotonic() < deadline, f"not within {seconds:.0f}s: {what}; the broker says {broker_wire.status()}"
        time.sleep(0.1)
    return got


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def queue() -> list[int]:
    return [ask["pid"] for ask in broker_wire.status()["queue"]]


@pytest.fixture
def device(tmp_path, monkeypatch) -> Iterator[Callable[[str], str]]:
    """This test's own broker daemon over memory that holds one of its models at a time; the model file of a name, made and pinned."""
    monkeypatch.delenv(broker_wire.LOCAL_ENV)
    monkeypatch.setenv("LLAMA_CPP_SERVER", str(canned_binary(tmp_path)))
    monkeypatch.setenv("PYTHONPATH", SRC)
    limits.changed(memory_bytes=3072 * MIB)
    daemon = subprocess.Popen([sys.executable, "-c", DAEMON], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def model(name: str) -> str:
        path = tmp_path / name
        if not path.exists():
            with path.open("wb") as out:
                out.write(b"GGUF" + b"\x00" * 64)
                out.truncate(1800 * MIB)
            pinned(path)
        return str(path)

    try:
        until(lambda: broker_wire.running() == daemon.pid, "the broker answers")
        yield model
    finally:
        try:
            for each in holding.holds():   # the holders this test's own `up`s started, under this test's own state
                holding.down([each], manager=ops.manager_for(), wait_s=10)
            with contextlib.suppress(OSError, ValueError, broker_wire.BrokerError):
                stop_started(broker_wire.status()["servers"])
        finally:
            kill_process_tree(daemon.pid)
            daemon.wait(timeout=10)


@pytest.fixture
def root(tmp_path):
    found = project(tmp_path / "project")
    spec(found, "junk-job")
    release(found)
    return found


@pytest.fixture
def served(device, monkeypatch) -> str:
    """The job model as a stand-in file the runner is to ask for, in a window this test's memory holds."""
    path = device(f"{backlog_keep.JOB_SERVE['model']}.gguf")
    monkeypatch.setattr(backlog_keep, "JOB_SERVE", {"model": path, "context": CONTEXT, "parallel": 1, "ahead": 0})
    return path


def runner() -> backlog_run.Host:
    """A runner whose broker, records, hold and server are the real ones; only what is no part of serving is given."""
    def start(words: list[str]) -> int:
        raise AssertionError(f"no job is run here: {words}")

    return backlog_run.Host(start, takes=lambda _model: True, code=lambda: "one code", land=lambda _root: [],
                          session=lambda _release, _root: types.SimpleNamespace(name="backlog-runner-1"), tell=lambda _root, _news: [],
                          post=lambda _root, _found: {"task": "task-1", "requester": "lead-main", "claimant": "backlog-runner-1"},
                          model=backlog_keep.JOB_MODEL)


def ready_hold() -> holding.Hold:
    return until(lambda: (found := backlog_keep.own_hold()) and found.status == "ready" and found, "the runner's server is ready")


def nothing_to_run(root: Path) -> None:
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"].setdefault("junk-job", {}).update(state="accepted"))


def test_the_runners_queued_ask_is_its_own_and_is_withdrawn_for_whoever_else_asks(root, device, served):
    blocker = public.up(device("blocker.gguf"), context=4096)   # a person's server holds the memory
    assert backlog_keep.serve().endswith("queued")
    until(queue, "the runner's ask waits")
    own = backlog_keep.own_hold()
    [ask] = broker_wire.status()["queue"]
    assert ask["pid"] == own.pid != os.getpid() and ask["lease"] != own.id, "the queue names no hold's id"
    host = runner()
    assert backlog_run._wanted_elsewhere(host, own) == ""
    kind, text = backlog_run.step(root, host)
    assert kind == "waiting" and "asked for is queued" in text and backlog_keep.own_hold().id == own.id
    theirs = public.up(device("theirs.gguf"), context=4096, wait=False)
    their = next(each for each in holding.holds() if each.id == theirs.lease)
    until(lambda: their.pid in queue(), "their ask waits")
    kind, text = backlog_run.step(root, host)
    assert kind == "serving" and "waited for by" in text
    until(lambda: queue() == [their.pid], "the runner's ask has left the broker's queue", 10.0)
    assert {each.id for each in holding.holds()} == {blocker.lease, theirs.lease}, "its holder and record are gone"
    public.down(blocker.lease)
    until(lambda: next(each for each in holding.holds() if each.id == theirs.lease).status == "ready", "theirs gets the memory")
    assert [Path(server["model"]).name for server in broker_wire.status()["servers"]] == ["theirs.gguf"]


def test_a_person_who_asks_for_the_job_model_in_the_runners_shape_keeps_it_when_the_runner_gives_back(root, served):
    host = runner()
    assert backlog_run.step(root, host)[0] == "serving"
    own = ready_hold()
    [server] = broker_wire.status()["servers"]
    [holder] = server["holders"]
    assert holder["pid"] == own.pid != os.getpid() and holder["lease"] == own.lease != own.id, "a holder process and the broker's own lease id"
    assert backlog_run._wanted_elsewhere(host, own) == ""
    until(lambda: backlog_run._not_free(host) == ("", served), "its own server is free to run a job on")
    assert backlog_ledger.last_seen() is None, "nothing of its own counted as somebody else's use"
    theirs = public.up(served, context=CONTEXT, parallel=1, reason="a person at work")
    assert not theirs.adopted and theirs.lease != own.id and theirs.port == own.port, "a hold of their own on the one server"
    assert backlog_run._wanted_elsewhere(host, own) == ""
    nothing_to_run(root)
    kind, text = backlog_run.step(root, host)
    assert kind == "serving" and "no job is ready" in text and backlog_keep.own_hold() is None
    [their] = holding.holds()
    assert their.id == theirs.lease and their.idle_s == 0, "on their own terms, not the runner's idle time"
    [server] = broker_wire.status()["servers"]
    assert [each["pid"] for each in server["holders"]] == [their.pid] and listening(theirs.port)


def test_a_refused_ask_for_the_job_model_leaves_the_runner_waiting_with_the_reason(root, served):
    class Looked(Exception):
        pass

    def looked(_seconds: float, _pid: int = 0) -> None:
        raise Looked

    limits.changed(memory_bytes=256 * MIB)   # the job model no longer fits this device at all
    host, said = dataclasses.replace(runner(), sleep=looked), []
    with pytest.raises(Looked):   # it comes to rest between looks instead of ending
        backlog_run.run(root, host, said.append)
    assert any("refused:" in line and "this machine lets a model use" in line for line in said), said
    assert holding.holds() == []


def test_the_runner_never_takes_a_persons_hold_for_its_own(root, served):
    theirs = public.up(served, context=CONTEXT, parallel=1, reason="a person at work")
    backlog_keep.serve()   # their server came up between the runner's look and its ask
    own = ready_hold()
    assert own.id != theirs.lease
    assert backlog_keep.unserve() == f"gave back its hold {own.id}"
    [their] = holding.holds()
    assert their.id == theirs.lease and listening(theirs.port)
