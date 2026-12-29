"""Replacing the daemon on a port with real daemon processes on a scratch state root: a restart ends with a daemon answering.

The daemons here are the real ones (`python -m poolhouse.fleet.launch`) on a scratch home and root; nothing is faked. A restart that
cannot start its successor must leave the previous daemon answering again, and one that works must end only once the new daemon answers,
twice in a row, the second against the daemon the first started.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from poolhouse import jobs, spawned
from poolhouse.fleet import daemon_control, handover, launch_health, launch_secret
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.launch import already_running
from poolhouse.fleet.remote import Member
from poolhouse.http import Options, request_json
from poolhouse.platform import exit_said
from tests.kit.ports import free_port

pytestmark = [pytest.mark.slow, pytest.mark.timeout(600)]

REPO = Path(__file__).resolve().parent.parent
UP_S = 240.0
"""How long a daemon on a loaded test machine is given to answer, and a restart to finish."""


class World:
    """A scratch state root and port, with the daemons started in them."""

    def __init__(self, base: Path) -> None:
        self.port = free_port()
        self.base, self.root = base, base / "root"
        self.env = {**os.environ, "POOLHOUSE_HOME": str(base / "home"), "HOME": str(base / "home"), "USERPROFILE": str(base / "home"),
                    "PYTHONPATH": str(REPO / "src"),
                    "PYTHONUNBUFFERED": "1", "POOLHOUSE_RUNTIME_ENSURE": "off"}
        self.logs = 0

    def launch(self, *extra: str) -> tuple[subprocess.Popen, Path]:
        self.logs += 1
        log = self.base / f"launch-{self.logs}.log"
        with log.open("ab") as out:
            child = subprocess.Popen([sys.executable, "-m", "poolhouse.fleet.launch", "--no-browser", "--port", str(self.port),
                                      "--root", str(self.root), *extra], env=self.env, stdout=out, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True)
        return child, log

    def answering(self) -> dict | None:
        return already_running(self.port)

    def up(self, child: subprocess.Popen) -> dict:
        deadline = time.monotonic() + UP_S
        while time.monotonic() < deadline:
            if (said := self.answering()) is not None:
                return said
            assert child.poll() is None, f"the daemon ended with status {child.returncode} before it answered"
            time.sleep(0.3)
        raise AssertionError("the daemon never answered")

    def end(self) -> None:
        """Stop every process that was started on this root, the way a person quits: through the daemon's own control first."""
        running = self.answering()
        if running is not None and running.get("launcher_control"):
            with contextlib.suppress(daemon_control.ControlError, OSError):
                daemon_control.request_replacement(self.root, self.port, running, "end")
        deadline = time.monotonic() + 60
        while self.answering() is not None and time.monotonic() < deadline:
            time.sleep(0.3)
        for one in psutil.process_iter(["cmdline"]):
            if str(self.base) in " ".join(one.info.get("cmdline") or []):
                one.terminate()


@pytest.fixture
def world(tmp_path):
    made = World(tmp_path)
    (tmp_path / "home").mkdir()
    yield made
    made.end()


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def test_the_launcher_serves_from_this_computer_what_the_window_reads_and_a_second_open_reuses_it(world):
    first, _ = world.launch("--host", "127.0.0.1")
    said = world.up(first)

    assert daemon_control.launch_of(world.root, world.port)[0] == sys.executable, "the daemon is a process of this system"
    assert launch_health.authenticated(world.port, world.root) is not None, "it proves itself with the identity kept here"
    record = launch_secret.read(world.root)
    assert record["port"] == world.port
    ticket = request_json(f"http://127.0.0.1:{world.port}/ui/launch/ticket", payload={}, method="POST",
                          options=Options(headers={"X-Poolhouse-UI": "1", launch_secret.HEADER: str(record["secret"])}, timeout=30))
    assert ticket["ticket"], "the launch secret kept here signs the window in"

    again, log = world.launch("--host", "127.0.0.1")
    assert again.wait(timeout=UP_S) == 0 and "already running" in _text(log), _text(log)[-1500:]
    assert world.answering()["launcher_control"] == said["launcher_control"]


def test_stop_closes_the_daemon_and_leaves_its_job_running(world):
    first, _ = world.launch("--host", "127.0.0.1")
    world.up(first)
    Member(f"http://127.0.0.1:{world.port}", load_or_create_token(world.root)).submit(
        ["python", "-m", "poolhouse.fleet.calibration", "--budget", "600"])

    def measuring() -> list[psutil.Process]:
        found = []
        for one in psutil.Process(first.pid).children(recursive=True):
            with contextlib.suppress(psutil.Error):
                if "poolhouse.fleet.calibration" in one.cmdline():
                    found.append(one)
        return found

    deadline = time.monotonic() + UP_S
    while not (job := measuring()):
        assert time.monotonic() < deadline, "the job never started"
        time.sleep(0.3)
    try:
        stop, log = world.launch("--stop")

        assert stop.wait(timeout=UP_S) == 0, _text(log)[-1500:]
        assert world.answering() is None, "the daemon still answers after a stop:\n" + _text(log)[-1500:]
        assert first.wait(timeout=60) == 0, "the daemon's process did not end cleanly"
        assert all(one.is_running() for one in job), "a stop ended the job"
    finally:
        for one in job:
            with contextlib.suppress(psutil.Error):
                one.kill()


def test_a_restart_whose_successor_cannot_start_leaves_the_previous_daemon_answering(world):
    first, _ = world.launch()
    before = world.up(first)

    restart, log = world.launch("--restart", "--mode", "bogus")
    code = restart.wait(timeout=UP_S)

    after = world.answering()
    assert after is not None, "NOTHING answers on the port after a restart whose successor could not start:\n" + _text(log)[-1500:]
    assert after["launcher_control"] != before["launcher_control"], "the previous daemon was started again, it is not the one that was told to stop"
    assert "the previous daemon answers again" in _text(log)
    assert code == 1, "a restart that did not happen says so in its status"


@pytest.mark.skipif(os.name != "nt", reason="elsewhere the launcher starts the daemon itself, as the tests around this one do")
def test_a_restart_on_windows_replaces_a_daemon_started_by_the_daemon_command(world):
    with (world.base / "daemon.log").open("ab") as out:
        first = subprocess.Popen([sys.executable, "-m", "poolhouse.cli.daemon", "--port", str(world.port), "--root", str(world.root)],
                                 env=world.env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    before = world.up(first)

    restart, log = world.launch("--restart")

    assert restart.wait(timeout=UP_S) == 0, "the restart did not end with the new daemon answering:\n" + _text(log)[-1500:]
    after = world.answering()
    assert after is not None and after["launcher_control"] != before["launcher_control"], _text(log)[-1500:]


def test_a_daemon_records_how_it_was_started_so_a_failed_replacement_can_start_it_again(world):
    first, _ = world.launch("--restart")
    world.up(first)
    command = daemon_control.launch_of(world.root, world.port)
    assert command is not None and command[0] == sys.executable and "--port" in command
    assert "--restart" not in command, "a restart is not replayed as one"


def test_a_restart_ends_once_the_new_daemon_answers_and_a_second_restart_replaces_that_one(world):
    first, _ = world.launch()
    generations = [world.up(first)["launcher_control"]]

    for _ in range(2):
        restart, log = world.launch("--restart")
        assert restart.wait(timeout=UP_S) == 0, "the restart did not end with the new daemon answering:\n" + _text(log)[-1500:]
        said = world.answering()
        assert said is not None and said["launcher_control"] not in generations, _text(log)[-1500:]
        generations.append(said["launcher_control"])
        record = daemon_control._record(world.root, world.port)
        assert record["instance"] == said["launcher_control"], "the answering daemon owns the launcher control record"


def test_two_restarts_started_together_are_both_carried_out_one_after_the_other(world):
    first, _ = world.launch()
    generations = [world.up(first)["launcher_control"]]
    one, log_one = world.launch("--restart")
    other, log_other = world.launch("--restart")
    assert one.wait(timeout=UP_S) == 0 and other.wait(timeout=UP_S) == 0, _text(log_one)[-800:] + _text(log_other)[-800:]
    said = world.answering()
    assert said is not None and said["launcher_control"] not in generations
    answers = _text(log_one).count("the replacement daemon answers") + _text(log_other).count("the replacement daemon answers")
    assert answers == 2, "each restart replaced the daemon and proved its successor, the second after the first:\n" + _text(log_one) + _text(log_other)


def test_a_second_launcher_waits_for_the_claim_of_the_first(tmp_path):
    order = []
    held = threading.Event()
    release = threading.Event()

    def first():
        with handover.claim(tmp_path / "root", 8770):
            held.set()
            release.wait(timeout=10)
            order.append("first done")

    def second():
        held.wait(timeout=10)
        with handover.claim(tmp_path / "root", 8770):
            order.append("second")

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for one in threads:
        one.start()
    held.wait(timeout=10)
    time.sleep(0.5)
    assert order == [], "the second launcher went ahead while the first still held the claim"
    release.set()
    for one in threads:
        one.join(timeout=10)
    assert order == ["first done", "second"]


@pytest.mark.skipif(os.name == "nt", reason="a shell kills itself with a signal")
@pytest.mark.parametrize("disclaimed", [False, True])
def test_a_process_that_was_killed_is_reported_as_killed_not_as_ended(tmp_path, disclaimed):
    with (tmp_path / "out").open("ab") as out:
        started = jobs.start(["/bin/sh", "-c", "kill -KILL $$"], out=out, disclaimed=disclaimed)
    child = spawned.child_of(started)
    deadline = time.monotonic() + 120
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    code = child.poll()
    assert code is not None and exit_said(code) == "killed by SIGKILL"


def test_a_host_is_brought_up_when_the_process_that_stopped_it_for_a_swap_is_killed(world):
    """The real guard process: it waits for the claim of the swap, and starts a real daemon once the swap's process is gone."""
    code = ("import sys, time; from pathlib import Path; from poolhouse import runtime_host; from poolhouse.fleet import handover\n"
            "root, port, bin_ = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]\n"
            "with handover.claim(root, port):\n"
            "    runtime_host._guard([str(port), str(root), bin_, 'a' * 32]); print('claimed', flush=True); time.sleep(600)\n")
    swap = subprocess.Popen([sys.executable, "-c", code, str(world.root), str(world.port), str(world.base / "bin")],
                            env=world.env, stdout=subprocess.PIPE, text=True)
    try:
        assert swap.stdout.readline().strip() == "claimed"
        assert world.answering() is None, "nothing is started while the swap still holds the claim"
    finally:
        swap.kill()
        swap.wait(timeout=30)
    deadline = time.monotonic() + UP_S
    while world.answering() is None and time.monotonic() < deadline:
        time.sleep(0.5)
    assert world.answering() is not None
