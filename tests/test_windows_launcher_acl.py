"""A launcher other accounts can read and run is accepted on Windows; one they can write is not."""

import sys

import pytest


def _grant(path, mask):
    import win32security
    everyone = win32security.ConvertStringSidToSid("S-1-1-0")
    descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, mask, everyone)
    win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION, None, None, acl, None)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_launcher_others_can_only_read_and_run_is_owned(tmp_path):
    import ntsecuritycon

    from poolhouse import windows_private
    target = tmp_path / "poolhouse-pool.exe"
    target.write_text("x")
    windows_private.restrict(target)
    _grant(target, ntsecuritycon.FILE_GENERIC_READ | ntsecuritycon.FILE_GENERIC_EXECUTE)
    assert windows_private.launcher_problem(target) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_folder_of_the_account_is_a_safe_storage_ancestor_on_windows(tmp_path):
    from pathlib import Path

    from poolhouse import windows_private

    folder = tmp_path / "folder"
    folder.mkdir(mode=0o700)   # Python 3.12 and later grant the owner's placeholder (OWNER RIGHTS), the system and the administrators
    assert windows_private.storage_problem(folder) == ""
    assert windows_private.storage_problem(Path(tmp_path.anchor)) == "", "the drive root is the system's"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_folder_another_account_can_write_is_not_a_safe_storage_ancestor_on_windows(tmp_path):
    import ntsecuritycon

    from poolhouse import windows_private

    folder = tmp_path / "folder"
    folder.mkdir()
    windows_private.restrict(folder)
    _grant(folder, ntsecuritycon.FILE_GENERIC_WRITE)
    assert windows_private.storage_problem(folder)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_the_storage_check_asks_windows_for_the_owner_and_never_for_a_user_id(tmp_path, monkeypatch):
    # validate_storage called os.getuid, which Windows has not: every delegate project check ended in an AttributeError
    from poolhouse import windows_private
    from poolhouse.activity import source_snapshot

    project = tmp_path / "project"
    project.mkdir()
    asked = []
    monkeypatch.setattr(windows_private, "storage_problem", lambda path: asked.append(path) or "")
    assert source_snapshot.validate_storage(project, ()) == project.resolve()
    assert asked[0] == project.resolve() and tmp_path.resolve() in asked
    monkeypatch.setattr(windows_private, "storage_problem", lambda path: "Windows permissions let another account change it")
    with pytest.raises(RuntimeError, match="foreign, writable or protected"):
        source_snapshot.validate_storage(project, ())


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_launcher_another_account_can_write_is_refused(tmp_path):
    import ntsecuritycon

    from poolhouse import windows_private
    target = tmp_path / "poolhouse-pool.exe"
    target.write_text("x")
    windows_private.restrict(target)
    _grant(target, ntsecuritycon.FILE_GENERIC_WRITE)
    assert windows_private.launcher_problem(target)
