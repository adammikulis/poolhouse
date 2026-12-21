"""Removing an installed ml-stack 0.2: what goes, what stays, and that running work is never ended.

Every install here is a folder tree made under ``tmp_path``, and every command to the operating system is recorded rather than run.
Processes that are stopped are stubs this file started itself.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse.fleet import autostart, launch, remove_ml_stack as old


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def places(root: Path, platform: str, *, system: bool = True) -> old.Places:
    user = root / "home"
    user.mkdir(exist_ok=True)
    return old.Places(user, user / "AppData" / "Local", user / "AppData" / "Roaming",
                      root / "system" if system else None, platform)


def person_made(at: old.Places) -> list[Path]:
    return [write(at.state / part) for part in ("bench/runs.ladybug", "train/a/model.gguf", "worlds/w.json", "ingest/page.md",
                                               "traind/files/dataset.jsonl", "traind/models/m.gguf")] + \
           [write(at.home / ".cache" / "huggingface" / "hub" / "weights")]


def old_state(at: old.Places) -> list[Path]:
    return [write(at.state / part) for part in ("machine-id", "rates.json", "traind/token", "traind/settings.json",
                                               "traind/chats/one.json", "llama.cpp/current/llama-server", "broker.json")] + \
           [write(at.home / ".cache" / "ml_stack" / "slots" / "a")]


class Recorded:
    """Stands in for the operating system: the commands asked for, a process table, and what was stopped."""

    def __init__(self, table: list[tuple[int, int, list[str]]] | None = None, tasks: tuple[str, ...] = ()):
        self.commands: list[list[str]] = []
        self.table = table or []
        self.stopped: list[int] = []
        self.tasks = set(tasks)

    def run(self, argv):
        self.commands.append(argv)
        if argv[:2] == ["schtasks", "/Query"]:
            return 0 if argv[3] in self.tasks else 1
        return 0

    def tools(self) -> old.Tools:
        return old.Tools(run=self.run, processes=lambda: self.table, stop=self.stopped.extend, sleep=lambda _s: None)


def mac_install(at: old.Places) -> None:
    venv = at.state / "venv"
    write(venv / "bin" / "ml-stack-traind")
    write(venv / "bin" / "ml-stack-serve")
    (at.home / ".local" / "bin").mkdir(parents=True)
    for name in ("ml-stack-traind", "ml-stack-serve"):
        (at.home / ".local" / "bin" / name).symlink_to(venv / "bin" / name)
    write(at.home / ".local" / "bin" / "ml-stack-mine", "a script the person wrote")
    write(at.home / "Library" / "LaunchAgents" / "com.ml-stack.traind.plist")
    write(at.system / "Library" / "LaunchDaemons" / "com.ml-stack.traind.system.plist")
    write(at.system / "Applications" / "ml-stack.app" / "Contents" / "MacOS" / "ml-stack")
    write(at.system / "opt" / "ml-stack" / "venv" / "bin" / "python")


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_the_mac_install_goes_and_what_the_person_made_stays(tmp_path):
    at = places(tmp_path, "darwin")
    mac_install(at)
    gone, kept = old_state(at), person_made(at)
    said = Recorded([(101, 1, ["/x/Python", str(at.home / ".local" / "bin" / "ml-stack-traind")]),
                     (102, 1, [str(at.system / "Applications/ml-stack.app/Contents/MacOS/ml-stack")])])

    outcome = old.remove(at, said.tools())

    assert outcome.started_at_login and not outcome.waiting and not outcome.left
    assert sorted(said.stopped) == [101, 102]
    assert [c[:3] for c in said.commands] == [["launchctl", "unload", "-w"], ["launchctl", "unload", "-w"]]
    assert not [path for path in gone if path.exists()], "old state survived"
    assert [path for path in kept if path.exists()] == kept, "something the person made went"
    for path in (at.state / "venv", at.system / "Applications" / "ml-stack.app", at.system / "opt" / "ml-stack",
                 at.home / "Library" / "LaunchAgents" / "com.ml-stack.traind.plist"):
        assert not path.exists(), path
    assert sorted(p.name for p in (at.home / ".local" / "bin").iterdir()) == ["ml-stack-mine"]
    assert not old.present(at), "a second start would do it all again"


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_the_open_window_and_its_web_views_are_not_work(tmp_path):
    at = places(tmp_path, "darwin")
    mac_install(at)
    program = at.system / "Applications" / "ml-stack.app" / "Contents" / "MacOS"
    said = Recorded([(20, 1, [str(program / "ml-stack-app")]), (21, 20, [str(program / "ml-stack-headless"), "--port", "8770"]),
                     (22, 20, ["/x/msedgewebview2.exe", "--type=renderer"]), (23, 22, ["/x/msedgewebview2.exe", "--type=gpu"])])

    outcome = old.remove(at, said.tools())

    assert not outcome.waiting, "an open window kept the old install"
    assert sorted(said.stopped) == [20, 21, 22, 23]
    assert not (at.system / "Applications" / "ml-stack.app").exists()


def test_the_windows_daemon_under_its_command_file_and_console_is_not_work(tmp_path):
    at = places(tmp_path, "win32", system=False)
    python = str(write(at.local / "ml-stack" / "venv" / "Scripts" / "python.exe"))
    wrapper = str(write(at.state / "ml-stack-traind.cmd"))
    said = Recorded([(30, 1, ["C:\\Windows\\SYSTEM32\\cmd.exe", "/c", wrapper]), (31, 30, [python, "-m", "ml_stack.fleet.daemon"]),
                     (32, 30, ["\\??\\C:\\Windows\\system32\\conhost.exe", "0x4"]), (33, 31, [python, "-m", "ml_stack.fleet.daemon"])])

    outcome = old.remove(at, said.tools())

    assert not outcome.waiting, "the daemon's own console kept the old install"
    assert sorted(said.stopped) == [30, 31, 33]
    assert not (at.local / "ml-stack" / "venv").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_nothing_is_removed_while_ml_stack_runs_work(tmp_path):
    at = places(tmp_path, "darwin")
    mac_install(at)
    before = old_state(at)
    python = str(at.state / "venv" / "bin" / "python")
    daemon = (7, 1, [python, "-m", "ml_stack.fleet.daemon"])
    for work in ([daemon, (8, 7, ["/bin/sleep", "600"])],                       # a job the daemon started
                 [daemon, (9, 1, [python, str(at.state / "venv" / "bin" / "ml-stack-bench")])],
                 [(10, 1, [str(at.state / "llama.cpp/current/llama-server"), "-m", "w.gguf"])],
                 [(11, 1, [str(at.state / "venv" / "bin" / "ml-stack"), "bench"])]):
        said = Recorded(work)
        outcome = old.remove(at, said.tools())
        assert outcome.waiting, work
        assert not outcome.removed and not said.stopped and not said.commands, work
        assert all(path.exists() for path in before) and (at.state / "venv").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_a_redirected_home_leaves_the_computer_wide_places_alone(tmp_path):
    everywhere = places(tmp_path, "darwin")
    mac_install(everywhere)
    at = places(tmp_path, "darwin", system=False)
    said = Recorded([(5, 1, ["/usr/bin/python3", "-m", "ml_stack.fleet.daemon"])])

    old.remove(at, said.tools())

    assert not said.stopped, "a process that is not under this home was stopped"
    assert (everywhere.system / "Applications" / "ml-stack.app").exists()
    assert (everywhere.system / "Library" / "LaunchDaemons" / "com.ml-stack.traind.system.plist").exists()
    assert not (at.state / "venv").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_the_windows_install_goes_and_a_source_checkout_stays(tmp_path):
    at = places(tmp_path, "win32")
    local = at.local / "ml-stack"
    checkout = write(local / "src" / "pyproject.toml")
    write(local / "venv" / "Scripts" / "python.exe")
    write(local / "uninstall.exe")
    write(local / "ml-stack.exe")
    write(at.local / "Programs" / "ml-stack" / "ml-stack-headless.exe")
    startup = write(at.appdata / "Microsoft/Windows/Start Menu/Programs/Startup/ml-stack-traind.cmd")
    kept = person_made(at)
    old_state(at)
    said = Recorded(tasks=("com.ml-stack.traind.login",))

    outcome = old.remove(at, said.tools())

    assert outcome.started_at_login and not outcome.left
    assert ["schtasks", "/Delete", "/F", "/TN", "com.ml-stack.traind.login"] in said.commands
    assert [str(local / "uninstall.exe"), "/S", f"_?={local}"] in said.commands
    assert checkout.exists() and all(path.exists() for path in kept)
    assert not startup.exists() and not (local / "venv").exists() and not (at.local / "Programs" / "ml-stack").exists()
    assert not old.present(at)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_a_computer_with_no_ml_stack_runs_no_command(tmp_path):
    at = places(tmp_path, "darwin")
    said = Recorded()
    assert not old.remove(at, said.tools()).removed
    assert said.commands == []


def stub(path: Path) -> subprocess.Popen:
    write(path, "import time\nprint('up', flush=True)\ntime.sleep(60)\n")
    child = subprocess.Popen([sys.executable, str(path)], stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "up"
    return child


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_the_running_daemon_is_stopped_and_work_is_not(tmp_path):
    at = places(tmp_path, sys.platform, system=False)
    work = stub(at.state / "venv" / "bin" / "ml-stack-bench")
    daemon = stub(at.state / "venv" / "bin" / "ml-stack-traind")
    tools = old.Tools(sleep=lambda _s: None)
    try:
        assert old.remove(at, tools).waiting
        assert daemon.poll() is None and work.poll() is None
        work.kill()
        work.wait(timeout=30)
        assert not old.remove(at, tools).waiting
        assert daemon.wait(timeout=30) is not None
        assert not (at.state / "venv").exists()
    finally:
        for child in (work, daemon):
            if child.poll() is None:
                child.kill()
                child.wait(timeout=30)


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_the_launcher_removes_ml_stack_before_it_starts(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    installed = write(tmp_path / "home" / ".ml-stack" / "venv" / "bin" / "ml-stack-traind")
    started = []

    assert launch.main(["--port", str(_free_port()), "--no-browser", "--root", str(tmp_path / "root")],
                       daemon_main=lambda arguments: started.append(installed.exists()) or 0) == 0

    assert started == [False]


@pytest.mark.parametrize(("had_login", "flags", "starts_now"), [(True, [], True), (False, [], True), (True, ["--next-login"], False)])
@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in install uses links and POSIX paths")
def test_the_installer_command_starts_at_login_only_where_ml_stack_did(tmp_path, monkeypatch, had_login, flags, starts_now):
    at = places(tmp_path, "darwin", system=False)
    write(at.state / "venv" / "bin" / "python")
    if had_login:
        write(at.home / "Library" / "LaunchAgents" / "com.ml-stack.traind.plist")
    asked = []
    recorded = Recorded().tools()
    monkeypatch.setattr(old, "here", lambda account=None: at)
    monkeypatch.setattr(old, "Tools", lambda: recorded)
    monkeypatch.setattr(autostart, "install",
                        lambda mode, start_now: asked.append((mode, start_now)) or autostart.Autostart(mode, installed=True))

    assert autostart.main(["replace-ml-stack", "--start-at-login", *flags]) == 0

    assert asked == ([("login", starts_now)] if had_login else [])
    assert not (at.state / "venv").exists()


def _free_port() -> int:
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


def test_a_command_reaches_its_program_as_one_argument_each_and_a_missing_program_is_a_failure(tmp_path):
    hostile = "a b'c\"$x;`id`|&>\nz"
    out = tmp_path / "argument"
    put = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])"

    assert old._run([sys.executable, "-c", put, str(out), hostile]) == 0
    assert out.read_text() == hostile

    assert old._run([str(tmp_path / "no-such-program"), hostile]) == 1
