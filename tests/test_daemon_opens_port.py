"""The daemon answers while a project folder does not. macOS can hold a launchd-started program's open of a folder under Documents for
good, and the git that waits there may not die when it is killed."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse import accountroots, build_update, runtime_git
from poolhouse.fleet import projects
from poolhouse.fleet.launch import already_running
from poolhouse.http import Options, ServerError, open_stream
from poolhouse.net import git as netgit
from tests.kit.ports import free_port
from tests.kit.stalled_git import StalledGit

REPO = Path(__file__).resolve().parent.parent
ANSWER_S = 60.0
"""A daemon's start on a busy machine; the stand-in git sleeps twice as long, so a start that waits for it misses this."""


def repository(path: Path) -> Path:
    path.mkdir()
    for words in (("init", "-q"), ("-c", "user.name=a", "-c", "user.email=a@invented.example", "commit", "-q", "--allow-empty", "-m", "x")):
        subprocess.run(["git", "-C", str(path), *words], check=True)
    return path


@pytest.fixture
def stalled(monkeypatch):
    """Stand in a git that does not answer, after the test has made what it needs with the real one."""
    made: list[StalledGit] = []

    def install(**how) -> StalledGit:
        made.append(StalledGit(**how).install(monkeypatch.setattr))
        return made[-1]

    yield install
    for one in made:
        one.end()


def page_status(port: int) -> int:
    """The status ``/ui/`` answers on ``port``, 0 while it does not."""
    try:
        with open_stream(f"http://127.0.0.1:{port}/ui/", options=Options(timeout=5)) as got:
            return got.status
    except ServerError:
        return 0


def registry_of(tmp_path: Path, checkout: Path) -> projects.ProjectRegistry:
    """A daemon's registry that has ``checkout`` on record from before."""
    row = {"id": projects.identity(checkout), "name": checkout.name, "root": str(checkout.resolve()), "source_machine": "device"}
    state = tmp_path / "state"
    state.mkdir()
    (state / "projects.json").write_text(json.dumps({"projects": [row]}), encoding="utf-8")
    return projects.ProjectRegistry(state, "device")


@pytest.mark.parametrize("unkillable", [False, True], ids=["never answers", "ignores being killed"])
def test_the_port_opens_while_git_is_stuck_in_a_project_folder(tmp_path, unkillable):
    checkout = repository(tmp_path / "project")
    pids, log, port = tmp_path / "pids", tmp_path / "daemon.log", free_port()
    pids.touch()
    program = ("import sys, pathlib; sys.path.insert(0, sys.argv.pop(1)); from tests.kit.stalled_git import StalledGit; "
               f"StalledGit(unkillable={unkillable}, pids=pathlib.Path(sys.argv.pop(1))).install(); "
               "from poolhouse.cli.daemon import main; sys.exit(main(sys.argv[1:]))")
    with log.open("ab") as out:
        process = subprocess.Popen([sys.executable, "-c", program, str(REPO), str(pids), "--root", str(tmp_path / "root"),
                                    "--host", "127.0.0.1", "--port", str(port), "--no-web"], cwd=checkout,
                                   env={**os.environ, "PYTHONPATH": str(REPO / "src"), "PYTHONUNBUFFERED": "1"},
                                   stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + ANSWER_S
            while already_running(port) is None:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"the daemon did not answer within {ANSWER_S:.0f} s:\n{log.read_text(errors='replace')[-3000:]}")
                time.sleep(0.2)
            assert pids.read_text(encoding="utf-8").split(), "no git was started, so nothing was stuck"
        finally:
            process.kill()
            process.wait(timeout=30)
            for pid in pids.read_text(encoding="utf-8").split():
                with contextlib.suppress(OSError):
                    os.kill(int(pid), getattr(signal, "SIGKILL", signal.SIGTERM))


def test_a_project_whose_folder_has_not_answered_is_listed_as_not_checked_yet(tmp_path, monkeypatch, stalled):
    registry = registry_of(tmp_path, repository(tmp_path / "project"))
    monkeypatch.setattr(projects, "LIST_WAIT_S", 0.5, raising=False)
    stalled(sleep_s=30)
    began = time.monotonic()
    [row] = registry.boards()
    assert time.monotonic() - began < 10
    assert (row["name"], row["available"], row.get("problem")) == ("project", False, "not checked yet")


def test_repeated_listings_of_a_stuck_folder_ask_it_once(tmp_path, monkeypatch, stalled):
    registry = registry_of(tmp_path, repository(tmp_path / "project"))
    monkeypatch.setattr(projects, "LIST_WAIT_S", 0.1, raising=False)
    git = stalled(sleep_s=5)
    for _ in range(4):
        registry.boards()
    assert len(git.started) == 1


def test_a_folder_the_system_withholds_is_said_to_be_unreadable_not_gone(tmp_path, stalled):
    registry = registry_of(tmp_path, repository(tmp_path / "project"))
    stalled(denied=True)
    [row] = registry.boards()
    assert row["available"] is False and row.get("problem", "").startswith("cannot be read")


FOLDERS = pytest.mark.parametrize("folder", ["project", "Documents/project"], ids=["an ordinary folder", "one macOS protects"])


def placed(tmp_path: Path, monkeypatch, folder: str) -> Path:
    """A checkout at ``folder`` of a stand-in account home, so what macOS protects is decided as it is for a person's own."""
    monkeypatch.setattr(accountroots, "account_home", lambda: tmp_path)
    (tmp_path / folder).parent.mkdir(exist_ok=True)
    return repository(tmp_path / folder)


@FOLDERS
def test_a_git_that_will_not_die_leaves_its_project_listed_as_unreadable(tmp_path, monkeypatch, stalled, folder):
    registry = registry_of(tmp_path, placed(tmp_path, monkeypatch, folder))
    monkeypatch.setattr(projects, "LIST_WAIT_S", 15, raising=False)
    monkeypatch.setattr(runtime_git, "LOCAL_S", 1, raising=False)
    monkeypatch.setattr(runtime_git, "REAP_S", 0.2, raising=False)
    stalled(unkillable=True, sleep_s=30)
    for _ in range(2):
        [row] = registry.boards()
        assert row["available"] is False and row.get("problem", "").startswith("cannot be read")
        assert ("macOS" in row["problem"]) == (folder.startswith("Documents") and sys.platform == "darwin")


def test_discovery_does_not_take_over_a_folder_that_was_registered(tmp_path):
    chosen, other = repository(tmp_path / "chosen"), tmp_path / "other"
    subprocess.run(["git", "-C", str(chosen), "worktree", "add", "-q", str(other)], check=True)
    registry = projects.ProjectRegistry(tmp_path / "state", "device")
    registry.register(chosen, projects.identity(chosen))
    registry.discover((other,))
    assert registry.boards()[0]["preferred"] is True


def test_a_local_git_call_does_not_have_the_network_time_limit(tmp_path, monkeypatch, stalled):
    checkout = repository(tmp_path / "project")
    monkeypatch.setattr(runtime_git, "LOCAL_S", 1, raising=False)
    stalled(sleep_s=30)
    began = time.monotonic()
    with pytest.raises(netgit.GitFailed, match="did not answer"):
        netgit.run(["rev-parse", "--show-toplevel"], cwd=checkout)
    assert time.monotonic() - began < 15


def test_no_second_git_waits_in_a_folder_whose_git_would_not_die(tmp_path, monkeypatch, stalled):
    monkeypatch.setattr(runtime_git, "REAP_S", 0.2, raising=False)
    git = stalled(unkillable=True, sleep_s=20)
    assert runtime_git.run(tmp_path, "status", timeout=1).returncode == 124
    began = time.monotonic()
    assert runtime_git.run(tmp_path, "status", timeout=1).returncode == 124
    assert len(git.started) == 1 and time.monotonic() - began < 1


@FOLDERS
def test_a_checkout_that_cannot_be_read_is_not_reported_as_another_branch(tmp_path, monkeypatch, stalled, folder):
    checkout = placed(tmp_path, monkeypatch, folder)
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    monkeypatch.setattr(build_update, "GIT_TIMEOUT", 1)
    stalled(sleep_s=5)
    status, said = build_update.fast_forward(checkout)
    assert status != 0 and "not the development branch" not in said and "could not read" in said
    assert ("Privacy & Security" in said) == (folder.startswith("Documents") and sys.platform == "darwin")


@pytest.mark.parametrize("verb", ["apply", "checkout", "reset", "worktree"])
def test_writing_a_whole_tree_keeps_the_long_limit(tmp_path, monkeypatch, stalled, verb):
    checkout = repository(tmp_path / "project")
    monkeypatch.setattr(runtime_git, "LOCAL_S", 1, raising=False)
    stalled(sleep_s=3)
    netgit.run([verb], cwd=checkout)


def test_a_git_that_ignores_being_killed_is_left_behind(tmp_path, monkeypatch, stalled):
    monkeypatch.setattr(runtime_git, "REAP_S", 1, raising=False)
    stalled(unkillable=True, sleep_s=30)
    began = time.monotonic()
    done = runtime_git.run(tmp_path, "status", timeout=1)
    assert time.monotonic() - began < 15
    assert done.returncode == 124


def test_the_page_answers_while_the_device_probe_has_not(tmp_path):
    log, port = tmp_path / "daemon.log", free_port()
    program = ("import sys, time; sys.path.insert(0, sys.argv.pop(1)); from poolhouse.fleet import daemon; "
               "daemon.DaemonRuntime.report = lambda self: time.sleep(600); "
               "from poolhouse.cli.daemon import main; sys.exit(main(sys.argv[1:]))")
    with log.open("ab") as out:
        process = subprocess.Popen([sys.executable, "-c", program, str(REPO), "--root", str(tmp_path / "root"),
                                    "--host", "127.0.0.1", "--port", str(port)],
                                   env={**os.environ, "PYTHONPATH": str(REPO / "src"), "PYTHONUNBUFFERED": "1"},
                                   stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + ANSWER_S
            while page_status(port) != 200:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"/ui/ did not answer within {ANSWER_S:.0f} s:\n{log.read_text(errors='replace')[-3000:]}")
                time.sleep(0.2)
        finally:
            process.kill()
            process.wait(timeout=30)
