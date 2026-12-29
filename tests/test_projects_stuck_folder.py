"""A project folder that does not answer holds up only the request that asked it, never another project's."""

from __future__ import annotations

import contextlib
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse import runtime_git
from poolhouse.fleet import projects
from poolhouse.net import git as netgit
from poolhouse.workspace import coding_routes
from tests.test_daemon_opens_port import repository

PROBE_S = 10.0


def current() -> bool:
    return True


class Stuck:
    """Holds the git calls made in one folder, from the ``skip``-th on, until `release`; every other call runs as it is."""

    def __init__(self, monkeypatch, folder: Path, *, skip: int = 0):
        self.folder, self.skip = folder.resolve(), skip
        self.seen = 0
        self.entered, self.release = threading.Event(), threading.Event()
        real = netgit.run

        def run(args, *more, cwd=None, **how):
            if cwd is not None and Path(cwd).resolve() == self.folder:
                self.seen += 1
                if self.seen > self.skip:
                    self.entered.set()
                    self.release.wait(60)
            return real(args, *more, cwd=cwd, **how)

        monkeypatch.setattr(netgit, "run", run)


@contextlib.contextmanager
def background(call, stuck: Stuck):
    """``call`` on a thread, waiting inside the stuck folder for the block; what it raised or returned is in the list."""
    got: list = []

    def work():
        try:
            got.append(call())
        except Exception as exc:  # noqa: BLE001 - handed to the test
            got.append(exc)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        assert stuck.entered.wait(PROBE_S), got
        yield got
    finally:
        stuck.release.set()
        thread.join(PROBE_S)


def made(tmp_path: Path):
    """A registry with one chosen project, and a second repository it has not been told about."""
    held, other = repository(tmp_path / "held"), tmp_path / "other"
    repository(other)
    commit = ("-c", "user.name=a", "-c", "user.email=a@invented.example", "commit", "-q", "--allow-empty", "-m", "another project")
    subprocess.run(["git", "-C", str(other), *commit], check=True)
    subprocess.run(["git", "-C", str(other), "remote", "add", "origin", "https://invented.example/other.git"], check=True)
    registry = projects.ProjectRegistry(tmp_path / "state", "device")
    registry.register(held, projects.identity(held))
    return registry, held, other


OPERATIONS = {
    "register": (lambda registry, held, ident: registry.register(held, ident), 3),   # its fourth git is the first once made under the lock
    "joinable": (lambda registry, held, ident: registry.joinable(ident), 0),
    "resolve": (lambda registry, held, ident: registry.resolve_coding_project(ident, current=current), 0),
    "choose": (lambda registry, held, ident: registry.select_coding(ident, "b" * 32, 0, current=current), 0),
    "share": (lambda registry, held, ident: registry.share(ident), 0),
}


@pytest.mark.parametrize("operation", OPERATIONS)
def test_one_stuck_folder_does_not_make_another_project_wait(tmp_path, monkeypatch, operation):
    registry, held, other = made(tmp_path)
    call, skip = OPERATIONS[operation]
    ident, wanted = projects.identity(held), projects.identity(other)
    stuck = Stuck(monkeypatch, held, skip=skip)
    done = threading.Event()

    def probe():
        registry.register(other, wanted)
        done.set()

    with background(lambda: call(registry, held, ident), stuck) as got:
        threading.Thread(target=probe, daemon=True).start()
        finished = done.wait(PROBE_S)
    assert finished, "registering another project waited for the stuck folder"
    assert not [one for one in got if isinstance(one, Exception)], got
    assert sorted(row["id"] for row in registry.boards()) == sorted([ident, wanted])


def test_two_registrations_of_one_project_at_once_make_one_row(tmp_path, monkeypatch):
    held = repository(tmp_path / "held")
    registry = projects.ProjectRegistry(tmp_path / "state", "device")
    ident = projects.identity(held)
    stuck = Stuck(monkeypatch, held, skip=1)
    with background(lambda: registry.register(held, ident), stuck), background(lambda: registry.register(held, ident), stuck):
        pass
    [row] = registry.boards()
    assert row["id"] == ident and registry.get(ident).chosen is True


def test_the_coding_catalogue_says_why_a_folder_that_does_not_answer_is_unavailable(tmp_path, monkeypatch):
    registry, held, _other = made(tmp_path)
    registry.select_coding(projects.identity(held), "b" * 32, 0, current=current)

    def unanswered(args, *more, **how):
        raise netgit.GitFailed("git did not answer in this folder", runtime_git.UNANSWERED)

    monkeypatch.setattr(netgit, "run", unanswered)
    monkeypatch.setattr(coding_routes, "catalogue", dict)
    monkeypatch.setattr(coding_routes.setup_context, "bind", lambda _: SimpleNamespace(current=current))
    with pytest.raises(ValueError, match=r"coding folder is unavailable: .*did not answer"):
        coding_routes.current_catalogue(SimpleNamespace(ui=SimpleNamespace(projects=registry)))
