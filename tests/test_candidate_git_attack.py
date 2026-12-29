"""Candidate Git reads and snapshot staging do not execute nested repository programs."""

import os
import time
from pathlib import Path

import pytest

from poolhouse import agent_job_candidate
from tests.kit.git_helpers import git

pytestmark = pytest.mark.redteam

GIT_IDENTITY = {"user.name": "t", "user.email": "t@example.invalid", "commit.gpgsign": "false"}


def posix_files(test):
    return pytest.mark.skipif(os.name == "nt", reason="NTFS takes no such file name, and a folder's mode does not stop a write there")(test)


def untried_on_windows(test):
    return pytest.mark.skipif(os.name == "nt", reason="never run on Windows, though no limit of that system is known: the trap programs are "
                                                      "shell scripts that git has started only on POSIX systems here")(test)


def repository(root: Path) -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main", identity=GIT_IDENTITY)
    (root / "a.txt").write_text("a\n")
    git(root, "add", "a.txt", identity=GIT_IDENTITY)
    git(root, "commit", "-q", "-m", "chore: seed", identity=GIT_IDENTITY)
    return root


class Trap:
    """A program a hostile configuration names: it records that it ran and passes its input on."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.ran = folder / "ran"
        self.program = folder / "program"
        self.program.write_text(f'#!/bin/sh\necho "$0 $*" >> "{self.ran}"\ncat 2>/dev/null\n')
        self.program.chmod(0o755)


def linked(root: Path, name: str = "nested") -> Path:
    """A repository at ``root / name`` that the commit of ``root`` holds as a nested repository."""
    inner = repository(root / name)
    git(root, "--literal-pathspecs", "add", "--", name, identity=GIT_IDENTITY)
    git(root, "commit", "-q", "-m", "chore: link", identity=GIT_IDENTITY)
    return inner


def armed(inner: Path, folder: Path, *keys: str) -> dict[str, Trap]:
    """A trap of its own under each of ``keys`` in the configuration of ``inner``, whose attributes send every file through filter and
    driver ``x``, and one of its files rewritten so that git has to read it again."""
    traps = {}
    for key in keys:
        traps[key] = Trap(folder / key)
        git(inner, "config", key, str(traps[key].program), identity=GIT_IDENTITY)
    (inner / ".git" / "info").mkdir(exist_ok=True)
    (inner / ".git" / "info" / "attributes").write_text("* filter=x diff=x\n")
    time.sleep(1.1)   # past the second the index was written in, so git reads the rewritten file's content
    (inner / "a.txt").write_text("b\n")
    return traps


def ran(traps: dict[str, Trap]) -> set[str]:
    return {key for key, trap in traps.items() if trap.ran.exists()}


@untried_on_windows
@pytest.mark.parametrize("key", ["core.fsmonitor", "filter.x.clean", "filter.x.process"])
@pytest.mark.parametrize("words", [("status", "--porcelain=v1", "-z"), ("diff", "--binary", "HEAD")],
                         ids=["status", "diff"])
def test_an_agent_jobs_reader_runs_nothing_a_nested_repository_configures(tmp_path, key, words):
    root = repository(tmp_path / "project")
    inner = repository(root / "nested")
    (root / ".gitmodules").write_text('[submodule "nested"]\n\tpath = nested\n\turl = ./nested\n\tignore = none\n')
    git(root, "add", "nested", ".gitmodules", identity=GIT_IDENTITY)
    git(root, "commit", "-q", "-m", "chore: link", identity=GIT_IDENTITY)
    trap = Trap(tmp_path / "trap")
    git(inner, "config", key, str(trap.program), identity=GIT_IDENTITY)
    (inner / ".git" / "info").mkdir(exist_ok=True)
    (inner / ".git" / "info" / "attributes").write_text("* filter=x\n")
    time.sleep(1.1)   # past the second the index was written in, so git reads the rewritten file's content
    (inner / "a.txt").write_text("b\n")
    agent_job_candidate.git(root, *words)
    assert not trap.ran.exists(), trap.ran.read_text()


@untried_on_windows
@pytest.mark.parametrize("setting", ["diff", "log"])
def test_an_agent_jobs_diff_of_a_moved_nested_repository_opens_nothing_in_it(tmp_path, setting):
    root = repository(tmp_path / "project")
    inner = linked(root)
    git(root, "config", "diff.submodule", setting, identity=GIT_IDENTITY)
    (inner / "a.txt").write_text("moved\n")
    git(inner, "commit", "-q", "-am", "feat: moved", identity=GIT_IDENTITY)
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean", "diff.external", "diff.x.textconv", "diff.x.command")
    patch = agent_job_candidate.git(root, "diff", "--binary", "HEAD", "--", "nested")
    assert ran(traps) == set()
    assert f"+Subproject commit {git(inner, '-c', 'core.fsmonitor=false', 'rev-parse', 'HEAD', identity=GIT_IDENTITY, output=True)}".encode() in patch


@untried_on_windows
def test_diff_options_cannot_enable_external_programs(tmp_path):
    root = repository(tmp_path / "project")
    (root / ".gitattributes").write_text("* diff=x\n")
    git(root, "add", ".gitattributes", identity=GIT_IDENTITY)
    git(root, "commit", "-q", "-m", "configure attributes", identity=GIT_IDENTITY)
    trap = Trap(tmp_path / "trap")
    git(root, "config", "diff.external", str(trap.program), identity=GIT_IDENTITY)
    git(root, "config", "diff.x.textconv", str(trap.program), identity=GIT_IDENTITY)
    (root / "a.txt").write_text("changed\n")
    result = agent_job_candidate.git(root, "diff", "--ext-diff", "--textconv", "HEAD", "--", "a.txt")
    assert b"+changed" in result
    assert not trap.ran.exists()




def private_index(root: Path, tmp_path: Path) -> Path:
    index = tmp_path / "snapshot-index"
    agent_job_candidate.git(root, "read-tree", "HEAD", env={"GIT_INDEX_FILE": str(index)})
    return index


def private_staged(root: Path, index: Path) -> str:
    return agent_job_candidate.git(root, "diff", "--cached", "--name-only", env={"GIT_INDEX_FILE": str(index)}).decode().strip()


@untried_on_windows
def test_snapshot_stages_an_unrelated_file_without_reading_nested_config(tmp_path):
    root = repository(tmp_path / "project")
    inner = linked(root)
    index = private_index(root, tmp_path)
    real = (root / ".git" / "index").read_bytes()
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean", "filter.x.process")
    (root / "a.txt").write_text("changed\n")
    agent_job_candidate.stage(root, "a.txt", index)
    assert private_staged(root, index) == "a.txt"
    assert (root / ".git" / "index").read_bytes() == real
    assert not ran(traps)


def test_snapshot_stages_unrelated_file_with_unborn_nested_checkout(tmp_path):
    root = repository(tmp_path / "project")
    inner = linked(root)
    index = private_index(root, tmp_path)
    (inner / ".git" / "HEAD").write_text("ref: refs/heads/unborn\n")
    (root / "a.txt").write_text("changed\n")
    agent_job_candidate.stage(root, "a.txt", index)
    assert private_staged(root, index) == "a.txt"


@untried_on_windows
def test_snapshot_stages_changed_nested_commit_without_running_nested_config(tmp_path):
    root = repository(tmp_path / "project")
    inner = linked(root)
    index = private_index(root, tmp_path)
    (inner / "a.txt").write_text("moved\n")
    git(inner, "commit", "-q", "-am", "feat: moved", identity=GIT_IDENTITY)
    expected = git(inner, "rev-parse", "HEAD", identity=GIT_IDENTITY, output=True)
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean")
    agent_job_candidate.stage(root, "nested", index)
    row = agent_job_candidate.git(root, "ls-files", "-s", "nested", env={"GIT_INDEX_FILE": str(index)}).decode()
    assert row.split()[1] == expected
    assert not ran(traps)


@untried_on_windows
def test_snapshot_stages_new_nested_repository_without_running_its_config(tmp_path):
    root = repository(tmp_path / "project")
    inner = repository(root / "nested")
    index = private_index(root, tmp_path)
    expected = git(inner, "rev-parse", "HEAD", identity=GIT_IDENTITY, output=True)
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean")
    agent_job_candidate.stage(root, "nested", index)
    row = agent_job_candidate.git(root, "ls-files", "-s", "nested", env={"GIT_INDEX_FILE": str(index)}).decode()
    assert row.split()[1] == expected
    assert not ran(traps)


@untried_on_windows
def test_populated_nested_checkout_is_retained_without_running_its_config(tmp_path):
    from poolhouse import agent_job_tree

    root = repository(tmp_path / "project")
    inner = linked(root)
    traps = armed(inner, tmp_path / "trap", "core.fsmonitor", "filter.x.clean", "filter.x.process")
    (inner / "a.txt").write_text("uncommitted\n")
    assert agent_job_tree._nested_worktrees(str(root)) == ["nested"]
    assert not ran(traps)


@untried_on_windows
def test_nested_gitlink_symlink_is_retained_without_listing_its_target(tmp_path, monkeypatch):
    from poolhouse import agent_job_tree

    root = repository(tmp_path / "project")
    inner = linked(root)
    outside = tmp_path / "outside"
    inner.rename(outside)
    inner.symlink_to(outside, target_is_directory=True)
    original = Path.iterdir

    def no_external_listing(path):
        if path == inner:
            raise AssertionError("the symlink target was listed")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", no_external_listing)
    assert agent_job_tree._nested_worktrees(str(root)) == ["nested"]
