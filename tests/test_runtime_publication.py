"""A runtime refresh for a tip origin does not hold yet builds nothing and the push that publishes it starts the build; a commit that is not on the development branch is refused."""

from __future__ import annotations

import json

import pytest
from test_runtime_trust import commit, git

from poolhouse import runtime_cli, runtime_coalesce, runtime_deploy, runtime_source

pytest_plugins = ["test_runtime_trust"]


@pytest.fixture
def unpublished(world, monkeypatch):
    """The world's repository with one commit on `dev` that `origin/dev` does not hold, and the spawned argv recorded."""
    tip = commit(world.repo, "unpushed.txt")
    started = []
    monkeypatch.setattr(runtime_cli, "_start_background", lambda argv: started.append(argv))
    return world, tip, started


def publish(world, sha):
    git(world.repo, "update-ref", "refs/remotes/origin/dev", sha)


def ensure_background(world, *words):
    return runtime_cli.main(["ensure", "--background", "--checkout", str(world.repo), *words])


def test_admission_tells_a_local_only_commit_from_one_that_is_not_on_the_branch(unpublished):
    world, tip, _ = unpublished
    with pytest.raises(runtime_source.Unpublished, match="published at origin/dev"):
        runtime_deploy.admit(world.repo, tip)
    with pytest.raises(runtime_deploy.DeployError, match="published at origin/dev") as refused:
        runtime_deploy.admit(world.repo, world.evil)
    assert not isinstance(refused.value, runtime_source.Unpublished)
    publish(world, tip)
    runtime_deploy.admit(world.repo, tip)


def test_a_background_refresh_of_an_unpublished_tip_builds_and_spawns_nothing(unpublished, monkeypatch, capsys):
    world, _, started = unpublished
    monkeypatch.setattr(runtime_deploy, "ensure", lambda *a, **k: pytest.fail("built an unpublished tip"))
    assert ensure_background(world) == 0
    assert started == [] and "the refresh that follows its push builds it" in capsys.readouterr().out


def test_the_push_that_publishes_the_tip_starts_its_build(unpublished):
    world, tip, started = unpublished
    assert ensure_background(world) == 0 and started == []
    publish(world, tip)
    assert ensure_background(world) == 0
    [argv] = started
    assert argv[0] == "ensure" and "--background" not in argv and "--automatic-from" in argv
    assert not {"--await-published", "--settle", "--now"} & set(argv)


def test_a_foreground_ensure_of_an_unpublished_tip_is_refused(unpublished, capsys):
    world, _, started = unpublished
    assert runtime_cli.main(["ensure", "--no-update", "--checkout", str(world.repo)]) == 1
    assert started == [] and "published at origin/dev" in capsys.readouterr().err


def test_a_background_refresh_of_a_commit_off_the_branch_is_refused(unpublished, capsys):
    world, _, started = unpublished
    assert ensure_background(world, "--ref", world.evil) == 1
    assert started == [] and "not on the development branch" in capsys.readouterr().err


def test_a_refresh_that_follows_the_tip_plans_it_against_the_selection_as_it_is_then(unpublished):
    world, tip, _ = unpublished
    args = runtime_cli.GROUP.parser().parse_args(["ensure", "--checkout", str(world.repo), "--no-update"])
    assert runtime_cli._retarget(args) is None
    publish(world, tip)
    plan = runtime_cli._retarget(args)
    assert plan.commit == tip and plan.automatic_from == tuple(json.loads(args.automatic_from))


def test_a_refresh_follows_a_tip_published_while_it_ran(unpublished):
    world, first, _ = unpublished
    publish(world, first)
    args = runtime_cli.GROUP.parser().parse_args(["ensure", "--checkout", str(world.repo), "--no-update"])
    built = []

    def run(plan):
        built.append(plan.commit)
        if len(built) == 1:
            second = commit(world.repo, "second.txt")
            publish(world, second)
        return runtime_deploy.Outcome("switched", plan.commit)

    runtime_coalesce.following(runtime_cli._retarget(args), lambda: runtime_cli._retarget(args), run)
    assert built[0] == first and len(built) == 2 and built[1] == git(world.repo, "rev-parse", "HEAD")
