"""app/android/emulator.py uses and stops only the emulator it started, on an adb server of its own, however the run ends.

The emulator and `adb` here are canned plumbing: stand-ins that record what they were asked and start nothing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "android"), str(ROOT / "src"), str(ROOT / "scripts")]

import emulator  # noqa: E402


class Server:
    """Canned adb server process: it ends when told to by `kill-server`."""

    pid = 1111
    returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("canned adb server", timeout)
        return self.returncode


class Canned:
    """Canned `adb` and emulator process: `booted` is what the boot question answers; `dies` ends the process while it starts."""

    pid = 4321

    def __init__(self, *, booted: bytes = b"1", dies: bool = False, hangs: bool = False):
        self.booted, self.dies, self.hangs = booted, dies, hangs
        self.asked: list[list[str]] = []
        self.started: list[str] = []
        self.environment: dict[str, str] = {}
        self.ended: list[int] = []
        self.guarded: list[tuple[str, int]] = []
        self.server, self.serving = Server(), []
        self.running = True
        self.returncode = None

    def run(self, command, *, env, **_):
        self.asked.append(command[1:])
        if command[-1] == "kill-server":
            self.server.returncode = 0
        if command[-2:] == ["emu", "kill"] and not self.hangs:
            self.running, self.returncode = False, 0
        return subprocess.CompletedProcess(command, 0, self.booted if "sys.boot_completed" in command else b"", b"")

    def start(self, command, *, env, stdout, **_):
        if command[-1] == "nodaemon":
            self.serving = command[1:]
            return self.server
        self.started, self.environment = command, env
        stdout.write(b"canned emulator log\n")
        if self.dies:
            self.running, self.returncode = False, 1
        return self

    def poll(self):
        return None if self.running else self.returncode

    def wait(self, timeout=None):
        if self.running:
            raise subprocess.TimeoutExpired("canned emulator", timeout)
        return self.returncode

    def protect(self, pid):
        self.guarded.append(("protect", pid))

    def release(self, pid):
        self.guarded.append(("release", pid))

    def end(self, pid):
        self.ended.append(pid)
        self.running, self.returncode = False, -9


def owned(home: Path, canned: Canned, **more):
    clock = iter(range(0, 1_000_000, 100))
    return emulator.owned(home, home / "sdk", run=canned.run, start=canned.start, guard=canned, end=canned.end,
                          rest=lambda group: None, pause=lambda _: None, say=lambda _: None,
                          **{"listening": lambda port: True, "clock": lambda: next(clock), **more})


def kills(canned: Canned) -> list[list[str]]:
    return [asked for asked in canned.asked if asked[-2:] == ["emu", "kill"]]


def test_every_adb_request_names_its_own_server_or_its_own_emulator_and_only_that_one_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setenv("ANDROID_SERIAL", "a-persons-phone")
    canned = Canned()
    with owned(tmp_path, canned) as device:
        port = int(canned.started[canned.started.index("-port") + 1])
        assert device.serial == f"emulator-{port}" and port in emulator.PORTS
    server = canned.serving[1]
    assert canned.serving == ["-P", server, "--one-device", emulator.NO_USB, "server", "nodaemon"]
    assert canned.environment["ANDROID_ADB_SERVER_PORT"] == server
    assert canned.asked[-1] == ["-P", server, "kill-server"]
    assert all(asked[:2] == ["-s", device.serial] for asked in canned.asked[:-1]), canned.asked
    assert kills(canned) == [["-s", device.serial, "emu", "kill"]]
    assert canned.guarded == [("protect", 1111), ("protect", 4321), ("release", 4321), ("release", 1111)] and canned.ended == []
    assert "ANDROID_SERIAL" not in canned.environment
    assert canned.environment["HOME"] == str(tmp_path / "emulator" / "home")
    assert canned.environment["ANDROID_AVD_HOME"] == str(tmp_path / "emulator" / "avd")
    assert canned.environment["ADB_LOCAL_TRANSPORT_MAX_PORT"] == "0"
    assert "-wipe-data" in canned.started and "-camera-back" not in canned.started


def test_it_shows_its_camera_the_picture_named_and_keeps_data_when_asked(tmp_path):
    picture = tmp_path / "code.png"
    picture.write_bytes(b"canned picture")
    canned = Canned()
    with owned(tmp_path, canned, keep_data=True, camera=picture):
        pass
    assert canned.started[canned.started.index("-camera-back") + 1] == f"imagefile:{picture.resolve()}"
    assert "-wipe-data" not in canned.started


def test_a_failure_while_it_is_used_still_stops_it(tmp_path):
    canned = Canned()
    with pytest.raises(RuntimeError), owned(tmp_path, canned):
        raise RuntimeError("a step broke")
    assert len(kills(canned)) == 1 and canned.asked[-1][-1] == "kill-server" and ("release", 4321) in canned.guarded


def test_one_that_dies_while_starting_is_reported_with_its_log_and_no_serial_is_told_to_stop(tmp_path):
    canned = Canned(dies=True)
    with pytest.raises(emulator.Broke, match="canned emulator log"), owned(tmp_path, canned):
        pytest.fail("a stopped emulator was handed out")
    assert kills(canned) == [], "the serial may be another emulator's by now"
    assert canned.asked[-1][-1] == "kill-server"


def test_one_that_never_boots_and_will_not_stop_is_ended_by_its_process_tree(tmp_path):
    canned = Canned(booted=b"0", hangs=True)
    with pytest.raises(emulator.Broke, match="did not finish starting"), owned(tmp_path, canned):
        pytest.fail("an emulator that did not start was handed out")
    assert canned.ended == [4321]


def test_no_adb_command_is_given_until_its_own_server_listens(tmp_path):
    canned, asked_before = Canned(), []
    heard = iter([False, False, True])
    listening = lambda port: asked_before.append(list(canned.asked)) or next(heard)  # noqa: E731
    with owned(tmp_path, canned, listening=listening, clock=lambda: 0):
        pass
    assert asked_before == [[], [], []], "a command before it listens starts a server that takes the computer's USB phones"


def test_a_server_that_never_listens_is_ended_and_no_emulator_is_started(tmp_path):
    canned = Canned()
    with pytest.raises(emulator.Broke, match="adb server did not start"), owned(tmp_path, canned, listening=lambda port: False):
        pytest.fail("an emulator was handed out with no adb server")
    assert canned.started == [] and [asked[-1] for asked in canned.asked] == ["kill-server"]
    assert canned.guarded == [("protect", 1111), ("release", 1111)]


def test_the_console_port_is_one_that_nothing_holds():
    assert emulator.console_port(lambda port: port not in {5600, 5603}) == 5604
    with pytest.raises(emulator.Broke):
        emulator.console_port(lambda port: False)
