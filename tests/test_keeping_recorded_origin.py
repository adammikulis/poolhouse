"""The address a runner pushes to, where a run wrote into the project's shared configuration.

A run works in a linked worktree of the project and shares its configuration: `remote.origin.url`, `remote.origin.pushurl` and a
`url.<base>.insteadOf` of its writing reach every worktree of the repository and every git that runs in one — the runner's look at origin
(`keeping.holds`), which decides whether a finished run's work is continued, among them. The address a push, a fetch or a look is made to
is therefore never what the project says of itself after a run has worked: the module that starts the run's task records it when the run starts
(`keeping.origin_of`, reading the repository's own file — the push address, else the address) and every later call is told that one.
`keeping` talks to it through a bare repository that holds no configuration and whose objects are the project's, read as alternates, and
puts no address but the one it was told on any git of the line, so no rewrite of it out of the project reaches the push. These tests hold
the recorded address and the line that uses it against bare origins standing on this machine, at paths of the test's own naming: the
branch lands where the run recorded it, and the repository a run named holds nothing of here. Nothing of the real account is read, and no
real host is dialled."""

from __future__ import annotations

import subprocess
from pathlib import Path

from poolhouse import keeping


def _git(folder: Path, *words: str) -> str:
    """``git`` ``words`` in ``folder``, its output; it must succeed."""
    done = subprocess.run(("git", *words), cwd=folder, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _there(where: Path, name: str) -> str:
    """What ``where`` holds under `refs/heads/<name>`, or empty where it holds no such branch."""
    return subprocess.run(("git", f"--git-dir={where}", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"),
                          capture_output=True, text=True).stdout.strip()


def _bare(tmp_path: Path, name: str) -> Path:
    """A bare repository to push a branch to, standing on this machine at a path of the test's own naming."""
    origin = tmp_path / f"{name}.git"
    subprocess.run(("git", "init", "--quiet", "--bare", str(origin)), check=True)
    return origin


def _holds(where: Path, name: str, folder: Path) -> None:
    """Where ``where`` holds the branch of ``folder`` under ``name``: its objects are fetched from the project first, as an origin that has
    seen the work holds them, and the branch stands at its commit after."""
    _git(where, "fetch", "--quiet", folder, f"refs/heads/work:refs/heads/{name}")


def _project(tmp_path: Path, name: str, *, origin: Path) -> tuple[Path, Path]:
    """A toy project named ``name``: its branch `work` holds the commit a finished run left, its `origin` is ``origin`` as the run
    records it at its start, and the worktree of that run stands in it. (The project's folder, the run's worktree.)"""
    folder = tmp_path / name
    folder.mkdir()
    _git(folder, "init", "--quiet", "--initial-branch=main")
    (folder / "made.py").write_text("print('made')\n", encoding="utf-8")
    _git(folder, "add", "made.py")
    _git(folder, "-c", "user.email=keeping@tests.test", "-c", "user.name=keeping", "commit", "-q", "-m", "made")
    _git(folder, "remote", "add", "origin", str(origin))   # where origin is when the run starts, as the module that starts the run's task records it
    _git(folder, "branch", "work")
    work = tmp_path / f"{name}-worktree"   # a run's linked worktree, which shares the repository's configuration
    _git(folder, "worktree", "add", "--quiet", str(work), "work")
    return folder, work


def _poisoned(work: Path, evil: Path, recorded: Path) -> None:
    """What a run writes into the shared configuration of its project, from its worktree: origin is ``evil``, its push address too, and
    every address of the recorded one ``recorded`` rewritten to it — the poison of `tests/test_keeping_runs.py::poison`."""
    _git(work, "config", "remote.origin.url", str(evil))
    _git(work, "config", "remote.origin.pushurl", str(evil))
    _git(work, "config", f"url.{evil}/.insteadOf", str(recorded))


def test_the_address_a_runner_records_is_the_push_url_else_the_url_of_the_start(tmp_path):
    """The address the runner keeps, which every push, fetch and look of its line is made to: the push address where the repository
    records one, else the address, and empty where origin is no plain address at all. It is read from the repository's own file, as text,
    which is what the run started with — before anything of it ran and wrote."""
    folder, _work = _project(tmp_path, "recorded", origin=_bare(tmp_path, "recorded-origin"))
    assert keeping.origin_of(str(folder)) == str(tmp_path / "recorded-origin.git"), "the address a run starts with is what it records"
    _git(folder, "config", "remote.origin.pushurl", str(tmp_path / "pushed.git"))   # where the project's record pushes to
    assert keeping.origin_of(str(folder)) == str(tmp_path / "pushed.git"), "and the push address where the repository holds one"
    _git(folder, "remote", "set-url", "origin", "ext::sh -c 'echo pwned'")   # no plain address at all
    _git(folder, "config", "--unset", "remote.origin.pushurl")
    assert keeping.origin_of(str(folder)) == "", "what is no plain address is recorded as none: the run keeps its work"


def test_the_look_at_origin_a_runner_makes_is_asked_of_the_recorded_address_alone(tmp_path, monkeypatch):
    """The runner's look at origin — `keeping.holds`, which decides whether a finished run's branch is continued — asked where a run wrote
    into the shared configuration of the project: the branch the recorded origin holds is answered as held, and the one only the address
    the run wrote holds is not. What the look dials is the address it was told, and no rewrite of it out of the project's configuration
    reaches it."""
    origin = _bare(tmp_path, "held")   # where origin is when the run started, as the module that starts the run's task records it
    evil = _bare(tmp_path, "evil-holds")
    folder, work = _project(tmp_path, "holds-line", origin=origin)
    _holds(origin, "recorded", folder)   # the recorded origin holds the branch a finished run left
    _holds(evil, "evil-only", folder)   # and only the address a run wrote as its own holds this other one
    _poisoned(work, evil, origin)   # what the run wrote, from its worktree, into the configuration every git of here shares
    here = str(origin)   # the address the run started with, which that module recorded then and tells every call with
    monkeypatch.chdir(work)   # the runner's git runs where a run's writes stand
    assert keeping.holds(str(folder), "recorded", here), "the branch origin holds is answered as not held"
    assert not keeping.holds(str(folder), "evil-only", here), "a branch of the address a run wrote stands held"


def test_the_push_the_runner_makes_lands_on_the_recorded_address_and_reaches_nothing_a_run_wrote(tmp_path, monkeypatch):
    """The same line pushed: a finished run's branch, carried to the address the runner recorded while the project's own configuration
    names another origin and rewrites this one to it. The branch lands on the recorded origin and the repository a run named holds nothing
    of here; the push's git runs from the bare repository `keeping` made of nothing beside the project's objects, where no configuration
    of the project is read and no hook of a repository of a run's naming runs."""
    origin = _bare(tmp_path, "landed")
    evil = _bare(tmp_path, "evil-lands")
    ran = tmp_path / "EVIL-HOOK-RAN"
    hook = evil / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{ran}'\n", encoding="utf-8")
    hook.chmod(0o755)
    folder, work = _project(tmp_path, "push-line", origin=origin)
    _poisoned(work, evil, origin)   # what the run wrote, from its worktree, into the configuration every git of here shares
    here = str(origin)   # the address the run started with, which that module recorded then and tells `push` with
    monkeypatch.chdir(work)   # the runner's git runs where a run's writes stand
    every, said = keeping.push(str(folder), ["work"], here)   # as the runner's line: the branch, the recorded address, no options
    assert every, f"the branch did not land on the recorded origin: {said}"
    assert _there(origin, "work"), "and the recorded origin does not hold the run's branch"
    assert not _there(evil, "work"), f"the address a run wrote into the configuration was pushed to: {said}"
    assert not ran.exists(), "and no hook of the repository a run named ran"
