"""The tidy that runs by itself: finished worktrees, the processes their tests left and the branches development holds."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import pytest
from close_work_kit import (
    DEV,
    ENV,
    LATER,
    REPO,
    Project,
    commit,
    end,
    git,
    gone,
    orphan,
    stand_ins,
    visible,
)

from poolhouse import branches, leftovers, tidy, trees


@pytest.fixture
def project(tmp_path):
    return Project(tmp_path)


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    return stand_ins(tmp_path / "bin", monkeypatch)


def swept(project, later: float = 0.0) -> list[str]:
    closed, _stayed = trees.sweep(project.root, time.time() + later, visible)
    return sorted(Path(done["path"]).name for done in closed)


def ran(project, **probes) -> str:
    probes.setdefault("working", visible)
    return "\n".join(tidy.run(project.root, tidy.Probes(**probes)))


def test_build_output_of_the_app_does_not_make_a_landed_tree_work(project):
    path = project.landed("built")
    for name in ("app/target/debug/node", "app/android/app/build/out.apk", "app/android/.gradle/cache",
                 "tests/_generated_metadata/m.json"):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text("x")
    row = trees.rows(project.root, time.time())[0]
    assert row["landed"] and row["dirty"] == 0


def test_a_finished_helpers_locked_tree_and_branches_go_while_the_lead_lives(project, stubs):
    path = project.landed("agent-done")
    project.harness_lock(path)
    assert swept(project, LATER) == [] and path.exists(), "a running helper keeps its lock"
    trees.finish(project.root, path)
    said = ran(project)
    assert not path.exists(), said
    assert "agent-done" not in project.branches() and "agent-done" not in project.remote_branches(), said


def test_a_resumed_helper_keeps_its_tree(project):
    path = project.landed("agent-back")
    project.harness_lock(path)
    trees.finish(project.root, path)
    trees.resume(project.root, path)
    assert swept(project, LATER) == [] and path.exists()


def test_a_finished_mark_lapses_when_the_tree_commits_again(project):
    path = project.landed("agent-again")
    project.harness_lock(path)
    trees.finish(project.root, path)
    commit(path, "more")
    project.merge("agent-again")
    assert swept(project, LATER) == [] and path.exists()


def test_another_lock_is_never_lifted(project):
    path = project.landed("agent-held")
    git(project.root, "worktree", "lock", "--reason", "kept for the release", str(path))
    trees.finish(project.root, path)
    assert swept(project, LATER) == [] and path.exists()


def test_a_finished_tree_with_unsaved_or_unlanded_work_stays(project, stubs):
    dirty, work = project.landed("agent-dirty"), project.work("agent-work")
    (dirty / "note").write_text("unsaved")
    for path in (dirty, work):
        project.harness_lock(path)
        trees.finish(project.root, path)
    ran(project)
    assert dirty.exists() and work.exists()
    assert {"agent-dirty", "agent-work"} <= project.branches() and "agent-work" in project.remote_branches()


def test_the_orphaned_test_process_of_a_finished_tree_is_stopped_and_the_tree_goes(project):
    path = project.landed("agent-orphan")
    trees.finish(project.root, path)
    left = orphan(path)
    try:
        assert swept(project) == ["agent-orphan"]
        assert gone(left) and not path.exists()
    finally:
        end(left)


def test_an_orphan_no_test_started_is_never_stopped(project):
    path = project.landed("agent-own")
    trees.finish(project.root, path)
    plain = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    left = orphan(path, plain)
    try:
        assert leftovers.stop(path) == [] and swept(project, LATER) == [] and path.exists() and not gone(left)
    finally:
        end(left)


def built(path: Path) -> Path:
    """A program inside the tree ``path``, where a build puts one (the repository ignores it)."""
    program = path / "app" / "target" / "debug" / "node"
    program.parent.mkdir(parents=True)
    program.symlink_to(sys.executable)
    return program


def untested() -> dict[str, str]:
    """The environment of a process no test started."""
    return {name: value for name, value in os.environ.items() if not name.startswith("PYTEST")}


@pytest.fixture
def apart():
    """A project outside pytest's folder: there, no command line names a test by where the tree lies."""
    with tempfile.TemporaryDirectory(prefix="tree-kit-") as where:
        yield Project(Path(where).resolve())


def test_a_program_run_from_inside_a_tree_that_no_test_started_is_never_stopped_and_keeps_the_tree(apart, tmp_path):
    path = apart.landed("agent-job")
    trees.finish(apart.root, path)
    job = orphan(tmp_path, untested(), program=built(path))   # somebody's job on the tree's own build, working elsewhere
    try:
        assert leftovers.found(path) == [] and leftovers.stop(path) == []
        assert swept(apart, LATER) == [] and path.exists() and not gone(job)
    finally:
        end(job)


def test_a_node_a_test_built_in_the_tree_and_left_running_is_stopped_and_the_tree_goes(apart, tmp_path):
    path = apart.landed("agent-built")
    trees.finish(apart.root, path)
    left = orphan(tmp_path, program=built(path))   # a test's, by the variables it inherited; it works elsewhere
    try:
        assert swept(apart) == ["agent-built"]
        assert gone(left) and not path.exists()
    finally:
        end(left)


@pytest.mark.parametrize("why", ["dirty", "unlanded", "occupied"])
def test_the_tidy_stops_nothing_in_a_tree_that_is_dirty_unlanded_or_occupied(project, why):
    path = project.work("agent-kept") if why == "unlanded" else project.landed("agent-kept")
    trees.finish(project.root, path)
    if why == "dirty":
        (path / "note").write_text("unsaved")
    started = [orphan(path)]
    if why == "occupied":
        started.append(orphan(path, untested()))
    try:
        assert swept(project, LATER) == [] and path.exists()
        assert not any(gone(each) for each in started)
    finally:
        for each in started:
            end(each)


def test_a_test_process_whose_parent_still_runs_is_no_orphan(project, tmp_path):
    path, told = project.tree("agent-kept"), tmp_path / "child"
    keeper = ("import os, pathlib, subprocess, sys, time; child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], "
              "cwd=sys.argv[1], env={**os.environ, 'PYTEST_VERSION': '9'}); pathlib.Path(sys.argv[2]).write_text(str(child.pid)); "
              "time.sleep(120)")
    parent = orphan(tmp_path, untested(), str(path), str(told), code=keeper)
    deadline = time.monotonic() + 10
    while not (told.exists() and told.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    child = psutil.Process(int(told.read_text()))
    try:
        assert leftovers.found(path) == [], "what started it still runs and may be waiting for it"
        end(parent)
        while child.ppid() != 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert [each.pid for each in leftovers.found(path)] == [child.pid]
    finally:
        end(parent)
        end(child)


def test_only_a_node_fixtures_state_folder_marks_a_process_as_a_tests(project):
    path = project.tree("agent-node")
    plain = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    started = [orphan(path, plain, word) for word in
               ("/tmp/mlx/node", "/tmp/mlx-community/model", "/tmp/mlab12cd_9/node", "/private/tmp/mlab12cd_9/node")]
    try:
        assert {each.pid for each in leftovers.found(path)} == {each.pid for each in started[2:]}
    finally:
        for each in started:
            end(each)


def test_a_process_of_a_running_test_is_left_alone(project):
    path = project.tree("busy")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=path)
    try:
        assert leftovers.found(path) == [] and child.poll() is None
    finally:
        child.kill()
        child.wait()


def test_a_tree_landed_on_origin_goes_before_the_primary_checkout_is_updated(project, stubs, tmp_path):
    path = project.work("agent-merged")
    trees.finish(project.root, path)
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(project.origin), str(other))
    git(other, "merge", "-q", "--no-ff", "-m", "merge the pull request", "origin/agent-merged")
    git(other, "push", "-q", "origin", DEV)
    said = ran(project)
    assert not path.exists(), said
    assert "agent-merged" not in project.branches() and "agent-merged" not in project.remote_branches(), said


def test_landed_branches_go_and_every_other_branch_stays(project, stubs):
    for name in ("fix/merged", "backup/kept", "release/1", "asked"):
        git(project.root, "branch", name)
        git(project.root, "push", "-q", "origin", name)
    project.work("open-work")
    git(project.root, "worktree", "remove", str(project.base / "open-work"))
    git(project.root, "push", "-q", "origin", f"{DEV}:main", f"{DEV}:fix/remote-only")
    git(project.root, "push", "-q", "origin", "open-work:fix/unlanded")
    said = ran(project, open_prs=lambda _root: {"asked"}, now=time.time() + LATER * 48)
    assert project.branches() == {DEV, "backup/kept", "release/1", "open-work"}, said
    assert project.remote_branches() == {DEV, "main", "backup/kept", "release/1", "asked", "open-work", "fix/unlanded"}, said


def test_a_claimed_branch_and_one_just_made_stay(project, stubs):
    git(project.root, "branch", "just-made")
    git(project.root, "branch", "claimed")
    ran(project, owned=lambda: {"claimed"})
    assert {"just-made", "claimed"} <= project.branches()


def test_remote_branches_stay_when_the_open_pull_requests_cannot_be_listed(project, stubs):
    git(project.root, "push", "-q", "origin", f"{DEV}:fix/merged")

    def unknown(_root):
        raise RuntimeError("gh is not signed in")

    said = ran(project, open_prs=unknown, now=time.time() + LATER * 48)
    assert "fix/merged" in project.remote_branches() and "gh is not signed in" in said


def test_a_branch_whose_change_development_took_back_is_kept(project, stubs):
    path = project.tree("reverted")
    tip = commit(path, "feature")
    commit(project.root, "advance")
    git(project.root, "cherry-pick", tip)
    git(project.root, "revert", "--no-edit", "HEAD")
    git(project.root, "push", "-q", "origin", DEV, "reverted")
    git(project.root, "worktree", "remove", str(path))
    said = ran(project, now=time.time() + LATER * 48)
    assert "reverted" in project.branches() and "reverted" in project.remote_branches(), said


def test_a_branch_development_holds_only_as_a_patch_is_kept_and_its_deletion_refused(project, stubs):
    path = project.tree("picked")
    tip = commit(path, "feature")
    commit(project.root, "advance")
    git(project.root, "cherry-pick", tip)
    git(project.root, "push", "-q", "origin", DEV, "picked")
    git(project.root, "worktree", "remove", str(path))
    said = ran(project, now=time.time() + LATER * 48)
    assert "picked" in project.branches() and "picked" in project.remote_branches(), said
    head = git(project.root, "rev-parse", "origin/picked")
    assert "development lacks" in branches.remote_refusal(project.root, "picked", head, open_prs=lambda _root: set())


def test_a_branch_just_pushed_from_development_with_no_commit_stays_on_origin_and_a_merged_one_goes_at_once(project, stubs):
    git(project.root, "push", "-q", "origin", f"{DEV}:fix/empty")
    path = project.landed("merged")
    git(project.root, "worktree", "remove", str(path))
    said = ran(project)
    assert "fix/empty" in project.remote_branches() and "merged" not in project.remote_branches(), said
    said = ran(project, now=time.time() + LATER * 48)
    assert "fix/empty" not in project.remote_branches(), said


def push_hook(project) -> None:
    hook = project.root / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\nPYTHON={sys.executable} exec sh {REPO / 'scripts' / 'hooks' / 'pre-push'} \"$@\"\n")
    hook.chmod(0o755)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    """The process is an agent's; ``gh`` lists one open pull request, from the branch `asked`."""
    stand_ins(tmp_path / "bin", monkeypatch, open_prs=("asked",))
    monkeypatch.setenv("CLAUDECODE", "1")


def test_the_close_out_deletes_a_held_branch_through_the_push_hook_and_nothing_else_does(project, agent):
    git(project.root, "push", "-q", "origin", f"{DEV}:fix/merged", f"{DEV}:fix/other")
    project.work("unlanded")
    push_hook(project)
    git(project.root, "fetch", "-q", "origin")
    by_hand = subprocess.run(["git", "-C", str(project.root), "push", "origin", "--delete", "fix/merged"], capture_output=True,
                             text=True, check=False, env={**ENV, "CLAUDECODE": "1"})
    assert by_hand.returncode and "deletions are not development pushes" in by_hand.stderr
    head = git(project.root, "rev-parse", "origin/unlanded")
    assert "development lacks" in branches.delete_remote(project.root, "origin", "unlanded", head)
    assert branches.delete_remote(project.root, "origin", "fix/merged", git(project.root, "rev-parse", DEV)) == ""
    assert project.remote_branches() == {DEV, "fix/other", "unlanded"}


@pytest.mark.parametrize("name,why", [("main", "protected"), (DEV, "protected"), ("release/2", "protected"),
                                      ("asked", "open pull request")])
def test_the_push_hook_refuses_the_close_out_what_must_stay(project, agent, name, why):
    if name != DEV:
        git(project.root, "push", "-q", "origin", f"{DEV}:{name}")
    push_hook(project)
    git(project.root, "fetch", "-q", "origin")
    said = branches.delete_remote(project.root, "origin", name, git(project.root, "rev-parse", DEV))
    assert why in said and name in project.remote_branches()


def test_nothing_is_started_in_the_background_off_the_persons_machine(project):
    assert tidy.start(project.root) is False
