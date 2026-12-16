"""The private object view a runtime build reads a commit through."""

from __future__ import annotations

from pathlib import Path

import pytest

from poolhouse import runtime_git


def test_the_view_reads_a_commit_of_the_checkout_on_every_platform(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    runtime_git.git(checkout, "init", "--quiet")
    (checkout / "a.txt").write_text("a")
    runtime_git.git(checkout, "add", "a.txt")
    runtime_git.git(checkout, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--quiet", "-m", "one")
    commit = runtime_git.git(checkout, "rev-parse", "HEAD")
    view = tmp_path / "view"
    runtime_git.object_view(checkout, view)
    alternates = (view / ".git/objects/info/alternates").read_bytes()
    assert b"\r" not in alternates and alternates.endswith(b"\n")
    assert runtime_git.git(view, "cat-file", "-t", commit) == "commit"


def test_a_git_call_runs_apples_own_git_where_the_machine_has_it_and_not_the_shim_that_asks_the_developer_tools_selector(tmp_path: Path) -> None:
    """The `/usr/bin/git` shim asks the selector at every call, over a second where its cache cannot be written (a fenced test run), and a
    supervisor that admits a runtime with several calls a pass then never finishes inside the time a swap is given."""
    if not runtime_git.APPLE_GIT.is_file():
        pytest.skip("this machine has no Apple command line tools git: the call runs the git of its PATH")
    assert runtime_git.program() == str(runtime_git.APPLE_GIT)
    runtime_git.git(tmp_path, "init", "--quiet")
    assert runtime_git.git(tmp_path, "rev-parse", "--git-dir") == ".git"
