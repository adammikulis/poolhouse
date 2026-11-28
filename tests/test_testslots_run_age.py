"""A run's waiting ages the run: its later requests start as old, so newer shorter runs do not pass it once per test.

Real leases, admission server and runner on a private slots directory with one worker; the broker's clock is moved forward
by hand, so no assertion depends on how long anything took."""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import testslots_rpc as rpc
import testslots_runner as runner

LONG, SHORT = 832, 50
"""Estimated seconds of work of the long run and of each short one."""

RUN = r'''
import sys, time
from pathlib import Path
import testslots_rpc

def await_file(name):
    while not Path(name).exists():
        time.sleep(.005)

for operation in ("ready", "collected"):
    with testslots_rpc.request(operation):
        pass
await_file(sys.argv[1])
with testslots_rpc.request("acquire", label="long::test_one"):
    await_file(sys.argv[2])
'''


def wait_until(condition) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(.005)


def labels(state: str) -> list[str]:
    return [record["label"] for record in rpc.testslots.status()[state]]


def published(label: str) -> bool:
    return label in labels("running") + labels("waiting")


class Broker:
    """The private broker of one test: the clock it reads, and the other runs' requests that are still open."""

    def __init__(self, monkeypatch) -> None:
        self.monkeypatch, self.ahead, self.open = monkeypatch, 0.0, []
        clock = SimpleNamespace(time=lambda: time.time() + self.ahead, monotonic=lambda: time.monotonic() + self.ahead,
                                time_ns=time.time_ns, sleep=time.sleep)
        for module in {rpc.testslots, runner.testslots}:
            monkeypatch.setattr(module, "time", clock)

    def estimate(self, seconds: int) -> None:
        """The estimate the next request is made with."""
        self.monkeypatch.setenv("DEV_TEST_ESTIMATE_S", str(seconds))

    def other(self, label: str, estimate: int = 0):
        """Another run's request, published now and held from its grant until the returned function is called."""
        self.estimate(estimate)
        let_go = threading.Event()

        def hold():
            rpc.testslots.EXPORT_LEASE.set(False)
            with rpc.testslots.lease(1, 1, label=label, say=lambda message: None):
                let_go.wait(60)

        thread = threading.Thread(target=hold, daemon=True)
        thread.start()
        self.open.append((let_go, thread))
        wait_until(lambda: published(label))

        def end():
            let_go.set()
            thread.join(30)
            assert not thread.is_alive()

        return end


@pytest.fixture
def broker(tmp_path, monkeypatch):
    for name in [name for name in os.environ if name.startswith("DEV_TEST_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("DEV_TEST_SLOTS_DIR", str(tmp_path / "slots"))
    monkeypatch.setenv("DEV_TEST_BUDGET", "1")
    made = Broker(monkeypatch)
    yield made
    for let_go, thread in made.open:
        let_go.set()
        thread.join(30)


def ask(server, label: str):
    """One test's request to a run's admission server, published when this returns."""
    connection = socket.create_connection(server.server_address, timeout=30)
    stream = connection.makefile("rwb")
    stream.write(json.dumps({"token": server.token, "operation": "acquire", "label": label, "parent": None,
                             "phase": "test", "heavy": False}).encode() + b"\n")
    stream.flush()
    wait_until(lambda: published(label))

    def release():
        assert "lease" in json.loads(stream.readline())
        stream.write(b'{"release": true}\n')
        stream.flush()
        wait_until(lambda: not published(label))
        stream.close()
        connection.close()

    return release


def test_a_long_runs_wait_ages_its_later_tests_and_short_runs_still_pass_it(broker):
    server = rpc.Admission()
    try:
        server.admitted.set()
        server.collected.set()
        holder = broker.other("holder")
        broker.estimate(LONG)
        first = ask(server, "long::test_one")
        broker.ahead += 580
        holder()
        holder = broker.other("holder two")
        first()
        broker.estimate(LONG)
        second = ask(server, "long::test_two")
        broker.ahead += 30
        short = broker.other("short", SHORT)
        holder()
        assert labels("running") == ["long::test_two"], "a newer short run passed a run that had already waited"
        second()
        short()

        # the run's age does not put it ahead of a short request that has waited longer than that request's own estimate
        holder = broker.other("holder three")
        short = broker.other("earlier short", SHORT)
        broker.ahead += SHORT + 10
        broker.estimate(LONG)
        third = ask(server, "long::test_three")
        holder()
        assert labels("running") == ["earlier short"]
        short()
        third()
    finally:
        server.finish()


def test_the_wait_for_a_runs_first_permit_ages_its_tests(broker, tmp_path):
    started, done, status = tmp_path / "start-test", tmp_path / "end-test", []
    holder = broker.other("holder")
    broker.estimate(LONG)
    environment = {**os.environ, "DEV_TEST_WRITE_DENY": "0", "PYTHONPATH": str(Path(runner.__file__).parent)}

    def supervise():
        runner.testslots.EXPORT_LEASE.set(False)
        status.append(runner.run_pytest([sys.executable, "-c", RUN, str(started), str(done)], 1, "long", env=environment))

    supervisor = threading.Thread(target=supervise, daemon=True)
    supervisor.start()
    try:
        wait_until(lambda: published("long: coordinator"))
        broker.ahead += 580
        holder()
        holder = broker.other("holder two")
        wait_until(lambda: labels("running") == ["holder two"])
        broker.estimate(LONG)
        started.touch()
        wait_until(lambda: published("long::test_one"))
        broker.ahead += 30
        short = broker.other("short", SHORT)
        holder()
        assert labels("running") == ["long::test_one"], "a newer short run passed a run that had waited to start"
        done.touch()
        short()
    finally:
        started.touch()
        done.touch()
        for let_go, _ in broker.open:
            let_go.set()
        supervisor.join(60)
    assert status == [0]
