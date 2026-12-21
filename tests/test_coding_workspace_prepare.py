"""A coding workspace is prepared from a person's Git repository on every platform, native Windows included."""
from __future__ import annotations

import os
import sys
from contextlib import nullcontext

import pytest

from poolhouse import private_path
from poolhouse.activity.source_snapshot import SourceSnapshot, git_output
from poolhouse.coding_workspace import Workspace
from tests.coding_storage import private_storage, remove_workspace


@pytest.fixture
def storage(tmp_path, monkeypatch):
    return private_storage(tmp_path, monkeypatch)


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    git_output(["init", "--quiet", str(root)], cwd=tmp_path)
    (root / "code.txt").write_text("hello")
    (root / "nested").mkdir()
    (root / "nested" / "deep.txt").write_text("deep")
    (root / "tool.sh").write_text("#!/bin/sh\n")
    if os.name != "nt":
        (root / "tool.sh").chmod(0o755)
    git_output(["add", "code.txt", "nested/deep.txt", "tool.sh"], cwd=root)
    if os.name == "nt":   # Windows has no execute bit: Git keeps it in the index
        git_output(["update-index", "--chmod=+x", "tool.sh"], cwd=root)
    (root / "untracked.txt").write_text("new")
    return root


def test_a_coding_workspace_is_prepared_from_a_git_repository(storage, repository):
    workspace = Workspace(repository)
    try:
        assert workspace.directory.is_relative_to(storage.resolve())
        assert {entry.path: entry.mode for entry in workspace.initial.entries} == {
            b"code.txt": b"100644", b"nested/deep.txt": b"100644", b"tool.sh": b"100755", b"untracked.txt": b"100644"}
        assert workspace.initial.left_out == () and workspace.initial.notes == ()
        assert (workspace.master / "nested" / "deep.txt").read_text() == "deep"
        listed = git_output(["ls-files", "-z"], cwd=workspace.master).split(b"\0")
        assert set(filter(None, listed)) == {b"code.txt", b"nested/deep.txt", b"tool.sh", b"untracked.txt"}
        assert not private_path.problem(workspace.directory) and not private_path.problem(workspace.master)
        assert workspace.receipt()["master"]["manifest"]["entries"]
        assert (repository / "code.txt").read_text() == "hello"
    finally:
        remove_workspace(workspace.directory)


def test_a_tool_run_in_a_prepared_workspace_publishes_its_change(storage, repository):
    """Two tool runs, each in a fresh working copy reached through the workspace's alias (a junction on Windows), publish into the master
    and never into the person's repository."""
    workspace = Workspace(repository)

    def write(text):
        def execute(stage):
            (stage.alias / "code.txt").write_text(text)
            return {}
        return execute

    try:
        for text in ("first", "second"):
            workspace.run(write(text), lambda _capture, _revision: nullcontext(), writable=True)
            assert (workspace.master / "code.txt").read_text() == text
            assert [change.path for change in workspace.changes] == [b"code.txt"]
        assert workspace.revision == 2
        assert (repository / "code.txt").read_text() == "hello"
    finally:
        remove_workspace(workspace.directory)


@pytest.mark.skipif(sys.platform != "win32", reason="the grants of a Windows folder")
def test_a_windows_repository_other_accounts_may_write_is_still_prepared(storage, repository):
    """A person's own repository on Windows is not held to the rule for Poolhouse's storage: a folder the machine's users may write (as a
    fresh folder outside the profile often is) is prepared, while the storage stays this account's alone."""
    import ntsecuritycon
    import win32security

    users = win32security.ConvertStringSidToSid("S-1-5-32-545")
    for path in (repository, repository / "code.txt"):
        descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION)
        acl = descriptor.GetSecurityDescriptorDacl()
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, users)
        win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION,
                                           None, None, acl, None)
    workspace = Workspace(repository)
    try:
        assert (workspace.master / "code.txt").read_text() == "hello"
        assert not private_path.problem(workspace.master)
    finally:
        remove_workspace(workspace.directory)


@pytest.mark.parametrize("name", [b"..\\outside.txt", b"a/..\\..\\outside.txt", b"C:outside.txt", b"a.txt:stream", b"../outside.txt"])
def test_a_git_name_that_would_leave_the_project_is_refused(tmp_path, monkeypatch, name):
    monkeypatch.setattr("poolhouse.activity.source_snapshot.WINDOWS", True)
    snapshot = SourceSnapshot.__new__(SourceSnapshot)
    snapshot.root, snapshot.parents = tmp_path, {tmp_path: None}
    with pytest.raises(RuntimeError, match="invalid source pathname"):
        snapshot.path(name)


@pytest.mark.parametrize("target", ["..\\outside.txt", "\\Windows\\win.ini", "/etc/passwd", "C:outside.txt"])
def test_a_link_that_windows_would_follow_out_of_the_project_is_outside(monkeypatch, target):
    monkeypatch.setattr("poolhouse.activity.source_snapshot.WINDOWS", True)
    assert not SourceSnapshot._inside(b"link", target)
    assert SourceSnapshot._inside(b"a/link", "..\\b.txt")
