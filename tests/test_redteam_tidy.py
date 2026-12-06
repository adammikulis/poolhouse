"""The tidy's and the close-out's processes (`git`, `gh`, `poolhouse-workspace`) are given names an attacker chooses: a branch of a
remote, a claim another agent made, the name of the pull request's branch, the folder the repository sits in. Each stays one
argument of a program started with no shell, and is read back as data.

PLUMBING ONLY: `gh` and `poolhouse-workspace` are canned stand-ins (close_work_kit); git and the files are real.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from close_work_kit import DEV, LATER, Project, git, stand_ins, visible

from poolhouse import branches, tidy

HOSTILE = ["fix/;touch${IFS}pwned", "fix/`touch${IFS}pwned`", "fix/$(touch${IFS}pwned)", "fix/a&&touch${IFS}pwned",
           "fix/x|touch${IFS}pwned", "fix/--upload-pack=touch${IFS}pwned"]
"""Branch names git accepts that a shell, or a program reading options, would act on."""


def untouched(project: Project) -> bool:
    """Whether nothing named `pwned` was made where a shell command of a hostile name would have made it."""
    return not [*project.base.rglob("pwned"), *Path.cwd().glob("pwned")]


def merged(project: Project) -> None:
    for name in HOSTILE:
        git(project.root, "branch", name)
        git(project.root, "push", "-q", "origin", name)


def tidied(project: Project, **probes) -> str:
    probes.setdefault("working", visible)
    return "\n".join(tidy.run(project.root, tidy.Probes(now=time.time() + LATER * 48, **probes)))


def test_a_hostile_branch_name_is_one_argument_when_the_tidy_deletes_it_here_and_on_origin(tmp_path, monkeypatch):
    stand_ins(tmp_path / "bin", monkeypatch)
    project = Project(tmp_path)
    merged(project)
    said = tidied(project)
    assert project.branches() == {DEV} and project.remote_branches() == {DEV}, said
    assert untouched(project)


def test_a_hostile_branch_with_an_open_pull_request_or_a_claim_is_kept_by_name(tmp_path, monkeypatch):
    kept, claimed, *rest = HOSTILE
    stand_ins(tmp_path / "bin", monkeypatch, open_prs=(kept,), claims=({"kind": "branch", "key": claimed, "owner": "agent-aaaaaa"},))
    project = Project(tmp_path)
    merged(project)
    said = tidied(project)
    assert project.remote_branches() == {DEV, kept, claimed}, said
    assert project.branches() == {DEV, claimed}, said
    assert branches.open_pull_requests(project.root) == {kept}
    assert tidy.claimed(project.root) == {claimed}
    assert untouched(project)


def test_a_folder_named_to_run_a_command_is_fetched_from_and_tidied_as_a_folder(tmp_path, monkeypatch):
    stand_ins(tmp_path / "bin", monkeypatch)
    project = Project(tmp_path / "a; touch pwned $(touch pwned) `touch pwned`")
    merged(project)
    assert tidy.fetch(project.root) == ""
    tidied(project)
    assert project.branches() == {DEV} and untouched(project)


@pytest.mark.parametrize("name", HOSTILE)
def test_a_hostile_remote_branch_is_deleted_only_by_its_exact_name(tmp_path, monkeypatch, name):
    stand_ins(tmp_path / "bin", monkeypatch)
    project = Project(tmp_path)
    merged(project)
    sha = git(project.root, "rev-parse", DEV)
    assert branches.delete_remote(project.root, "origin", name, sha) == ""
    assert project.remote_branches() == {DEV, *HOSTILE} - {name}
    assert untouched(project)
