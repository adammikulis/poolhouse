"""The private object view a runtime build reads a commit through."""

from __future__ import annotations

from pathlib import Path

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
