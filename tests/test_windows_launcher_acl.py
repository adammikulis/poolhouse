"""What a launcher or a storage folder may grant on Windows: others may read and run a launcher but not write it, and a folder of a storage's
ancestry that another account could remove, rename away, write or take over is refused whoever owns it.

The grants are built in memory where a folder owned by the system cannot be made by an ordinary account, and on real folders where it can.
What an elevated account makes belongs to the Administrators group (the CI runner's account is one), and that is still its own."""

import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse.board import credentials
from poolhouse.private_path import problem

EVERYONE, SYSTEM, ADMINISTRATORS, CREATOR_OWNER = "S-1-1-0", "S-1-5-18", "S-1-5-32-544", "S-1-3-0"


def _sid(text):
    import win32security
    return win32security.ConvertStringSidToSid(text)


def _user():
    from poolhouse import windows_private
    return windows_private._user()


def _security(path):
    import win32security
    return win32security.GetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT, win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)


def _account_only(path):
    """``path`` owned by this account and granted to it alone, whoever made it."""
    import ntsecuritycon
    import win32security

    user = _user()
    acl = win32security.ACL()
    flags = win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE if Path(path).is_dir() else 0
    acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, user)
    win32security.SetNamedSecurityInfo(
        str(path), win32security.SE_FILE_OBJECT,
        win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        user, None, acl, None)


def _grant(path, mask):
    import win32security
    descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, mask, _sid(EVERYONE))
    win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION, None, None, acl, None)


class _Descriptor:
    def __init__(self, owner, acl):
        self.owner, self.acl = owner, acl

    def GetSecurityDescriptorOwner(self):
        return self.owner

    def GetSecurityDescriptorDacl(self):
        return self.acl


def _described(monkeypatch, owner, acl):
    """Make Windows answer that every path is owned by ``owner`` (a SID text, or the user when None) and holds ``acl``."""
    import win32security
    monkeypatch.setattr(win32security, "GetNamedSecurityInfo",
                        lambda *_a, **_k: _Descriptor(_user() if owner is None else _sid(owner), acl))


def _acl(*entries):
    """An ACL of allowed entries ``(sid text, rights, flags)``."""
    import win32security
    acl = win32security.ACL()
    for who, rights, flags in entries:
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, rights, _sid(who))
    return acl


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_launcher_others_can_only_read_and_run_is_owned(tmp_path):
    import ntsecuritycon

    from poolhouse import windows_private
    target = tmp_path / "poolhouse-pool.exe"
    target.write_text("x")
    _account_only(target)
    _grant(target, ntsecuritycon.FILE_GENERIC_READ | ntsecuritycon.FILE_GENERIC_EXECUTE)
    assert windows_private.launcher_problem(target) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_launcher_another_account_can_write_is_refused(tmp_path):
    import ntsecuritycon

    from poolhouse import windows_private
    target = tmp_path / "poolhouse-pool.exe"
    target.write_text("x")
    _account_only(target)
    _grant(target, ntsecuritycon.FILE_GENERIC_WRITE)
    assert windows_private.launcher_problem(target)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_folder_of_the_account_is_a_safe_storage_base_on_windows(tmp_path):
    from poolhouse import windows_private

    folder = tmp_path / "folder"
    folder.mkdir(mode=0o700)   # Python 3.12 and later grant the owner's placeholder (OWNER RIGHTS), the system and the administrators
    assert windows_private.storage_problem(folder, base=True) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_folder_another_account_can_write_is_not_a_safe_storage_ancestor_on_windows(tmp_path):
    import ntsecuritycon

    from poolhouse import windows_private

    folder = tmp_path / "folder"
    folder.mkdir()
    _account_only(folder)
    _grant(folder, ntsecuritycon.FILE_GENERIC_WRITE)
    assert windows_private.storage_problem(folder)
    assert windows_private.storage_problem(folder, base=True)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_system_owned_ancestor_another_account_can_remove_or_take_over_is_refused(monkeypatch):
    import ntsecuritycon

    from poolhouse import windows_private
    # the drive root and the Users folder are owned by the system and hold no such grant; any other folder that does is not the system's own
    for name in ("FILE_DELETE_CHILD", "DELETE", "WRITE_DAC", "WRITE_OWNER", "GENERIC_ALL", "FILE_ALL_ACCESS"):
        _described(monkeypatch, SYSTEM, _acl((EVERYONE, getattr(ntsecuritycon, name), 0)))
        assert windows_private.storage_problem(Path("C:/work")), name


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_system_owned_ancestor_may_let_others_create_names_and_pass_rights_to_what_it_holds(monkeypatch):
    import ntsecuritycon
    import win32security

    from poolhouse import windows_private
    create = ntsecuritycon.FILE_ADD_FILE | ntsecuritycon.FILE_ADD_SUBDIRECTORY | ntsecuritycon.FILE_WRITE_DATA | ntsecuritycon.FILE_APPEND_DATA
    held = win32security.INHERIT_ONLY_ACE | win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
    _described(monkeypatch, ADMINISTRATORS, _acl((EVERYONE, create, 0), (EVERYONE, ntsecuritycon.FILE_ALL_ACCESS, held)))
    assert windows_private.storage_problem(Path("C:/work")) == ""
    _described(monkeypatch, SYSTEM, _acl((EVERYONE, ntsecuritycon.DELETE, 0)))
    assert windows_private.storage_problem(Path("C:/")) == "", "a volume cannot be deleted"
    assert windows_private.storage_problem(Path("C:/work")), "a folder can"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_the_base_folder_is_held_to_the_full_rule_whoever_owns_it(monkeypatch):
    import ntsecuritycon

    from poolhouse import windows_private
    _described(monkeypatch, ADMINISTRATORS, _acl((EVERYONE, ntsecuritycon.FILE_GENERIC_WRITE, 0)))
    assert windows_private.storage_problem(Path("C:/work"), base=True), "another account may write the folder the storage is"
    assert windows_private.storage_problem(Path("C:/work")) == "", "above it, the system's own folder may let others create names"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_the_right_to_remove_a_child_is_a_write(monkeypatch):
    import ntsecuritycon

    from poolhouse import windows_private
    _described(monkeypatch, None, _acl((EVERYONE, ntsecuritycon.FILE_DELETE_CHILD, 0)))
    assert windows_private.launcher_problem(Path("C:/work/launcher.exe"))
    assert windows_private.storage_problem(Path("C:/work"))


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_an_object_grant_counts_like_any_other(monkeypatch):
    import ntsecuritycon
    import pywintypes
    import win32security

    from poolhouse import windows_private
    acl = win32security.ACL()
    acl.AddAccessAllowedObjectAce(win32security.ACL_REVISION_DS, 0, ntsecuritycon.FILE_GENERIC_WRITE,
                                  pywintypes.IID("{bf967aba-0de6-11d0-a285-00aa003049e2}"), None, _sid(EVERYONE))
    _described(monkeypatch, None, acl)
    assert windows_private.launcher_problem(Path("C:/work/launcher.exe"))
    assert windows_private.storage_problem(Path("C:/work"))


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_permission_entry_that_cannot_be_read_is_a_refusal(monkeypatch):
    import pywintypes

    from poolhouse import windows_private

    class Unreadable:
        def __init__(self, failure):
            self.failure = failure

        def GetAceCount(self):
            return 1

        def GetAce(self, index):
            raise self.failure

    # pywin32 raises NotImplementedError for every entry type but the plain, object and audit ones (callback and compound entries)
    for failure in (pywintypes.error(87, "GetAce", "the parameter is incorrect"), NotImplementedError("ACE type 9")):
        _described(monkeypatch, None, Unreadable(failure))
        assert "could not be read" in windows_private.launcher_problem(Path("C:/work/launcher.exe")), failure
        assert "could not be read" in windows_private.storage_problem(Path("C:/work")), failure
        assert "could not be read" in windows_private.storage_problem(Path("C:/work"), base=True), failure
    _described(monkeypatch, SYSTEM, Unreadable(NotImplementedError("ACE type 4")))
    assert "could not be read" in windows_private.storage_problem(Path("C:/work")), "an ancestor of the system's too"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_an_inherit_only_creator_owner_entry_is_no_grant_on_the_folder_it_is_in(monkeypatch):
    import ntsecuritycon
    import win32security

    from poolhouse import windows_private
    held = win32security.INHERIT_ONLY_ACE | win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
    user = windows_private._user()
    acl = _acl((CREATOR_OWNER, ntsecuritycon.FILE_ALL_ACCESS, held))
    acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, 0, ntsecuritycon.FILE_ALL_ACCESS, user)
    _described(monkeypatch, None, acl)
    assert windows_private.storage_problem(Path("C:/work")) == "", "a pattern for the owner of what is made in the folder"
    assert windows_private.storage_problem(Path("C:/work"), base=True) == ""
    assert windows_private.launcher_problem(Path("C:/work/launcher.exe")), "the launcher rule is no looser than it was"
    _described(monkeypatch, None, _acl((CREATOR_OWNER, ntsecuritycon.FILE_ALL_ACCESS, 0)))
    assert windows_private.storage_problem(Path("C:/work")), "an entry that applies to the folder itself is still refused"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_the_storage_check_asks_windows_for_the_owner_and_never_for_a_user_id(tmp_path, monkeypatch):
    # validate_storage called os.getuid, which Windows has not: every agent job project check ended in an AttributeError
    from poolhouse import windows_private
    from poolhouse.activity import source_snapshot

    project = tmp_path / "project"
    project.mkdir()
    asked = []
    monkeypatch.setattr(windows_private, "storage_problem", lambda path, base=False: asked.append((path, base)) or "")
    assert source_snapshot.validate_storage(project, ()) == project.resolve()
    assert asked[0] == (project.resolve(), True) and all(not base for _path, base in asked[1:])
    assert tmp_path.resolve() in [path for path, _base in asked]
    monkeypatch.setattr(windows_private, "storage_problem", lambda path, base=False: "Windows permissions let another account change it")
    with pytest.raises(RuntimeError, match="is not private to this account \\(Windows permissions let another account change it\\)"):
        source_snapshot.validate_storage(project, ())


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows permissions")
def test_what_this_process_makes_is_its_own_and_what_another_owns_is_not(tmp_path, monkeypatch):
    # an elevated account's new folders belong to the Administrators group: `restrict` refused every one it had just made
    from poolhouse import private_path, windows_private

    made = tmp_path / "made"
    made.mkdir()
    windows_private.restrict(made)
    assert private_path.problem(made) == ""
    _described(monkeypatch, SYSTEM, _acl())
    with pytest.raises(ValueError, match="belongs to another user"):
        windows_private.validate(made)
    assert windows_private.problem(made).endswith("belongs to another user")


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows permissions")
def test_a_folder_not_made_yet_may_be_made_in_a_profile_the_system_owns(tmp_path, monkeypatch):
    # Windows gives a user's profile folder to SYSTEM, so a first start, with nothing under it yet, was refused as another account's
    import ntsecuritycon

    from poolhouse import windows_private

    every = ntsecuritycon.FILE_ALL_ACCESS
    user = _user()
    profile = _acl((SYSTEM, every, 0), (ADMINISTRATORS, every, 0))
    profile.AddAccessAllowedAce(2, every, user)
    _described(monkeypatch, SYSTEM, profile)
    windows_private.validate(tmp_path / ".poolhouse" / "traind" / "launcher-control")
    with pytest.raises(ValueError, match="belongs to another user"):
        windows_private.validate(tmp_path)   # a storage folder itself is still this account's alone


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows permissions")
@pytest.mark.parametrize("owner, rights", [(SYSTEM, "FILE_ADD_SUBDIRECTORY"), (SYSTEM, "FILE_DELETE_CHILD"),
                                           ("S-1-5-21-1-2-3-1001", "FILE_READ_DATA")], ids=["others create", "others remove", "another user"])
def test_a_folder_not_made_yet_is_refused_where_another_account_has_a_hand(tmp_path, monkeypatch, owner, rights):
    import ntsecuritycon

    from poolhouse import windows_private

    _described(monkeypatch, owner, _acl((EVERYONE, getattr(ntsecuritycon, rights), 0)))
    with pytest.raises(ValueError, match="belongs to another user"):
        windows_private.validate(tmp_path / "not-made")


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows permissions")
def test_workspace_namespace_does_not_depend_on_writable_temp(tmp_path, monkeypatch):
    from poolhouse import windows_private
    from poolhouse.activity import source_snapshot

    # A machine may put TEMP directly beneath its system-owned drive root.
    monkeypatch.setattr(source_snapshot.tempfile, "gettempdir", lambda: "C:\\Temp")
    # The isolated pytest temp root is itself beneath Windows Temp; exercise the
    # real ACL of our new namespace while avoiding that unrelated ancestor.
    monkeypatch.setattr(source_snapshot, "validate_storage", lambda base, protected: base.resolve(strict=True))
    appdata = tmp_path / "AppData" / "Local"
    appdata.mkdir(parents=True)
    monkeypatch.setattr(source_snapshot.home, "user_home", lambda: tmp_path)
    monkeypatch.setattr(source_snapshot, "_local_appdata", lambda: appdata)
    first = source_snapshot.private_namespace({}, "first-")
    second = source_snapshot.private_namespace({}, "second-")
    assert first != second and first.parent == second.parent == appdata / "PoolhouseWorkspaces"
    assert not windows_private.storage_problem(first.parent, base=True)
    # the namespace outlives the run: one made elevated is the user's, so an unelevated run still owns it
    assert _security(first.parent).GetSecurityDescriptorOwner() == _user()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows permissions")
def test_a_workspace_directory_belongs_to_and_grants_the_user_alone(tmp_path, monkeypatch):
    # the coding workspace refuses a directory another account may use, and the mode mkdtemp gives it grants the system and administrators
    from poolhouse import private_path
    from poolhouse.activity import source_snapshot

    appdata = tmp_path / "AppData" / "Local"
    base = appdata / "PoolhouseWorkspaces"
    base.mkdir(parents=True)
    _account_only(appdata)
    _account_only(base)
    monkeypatch.setattr(source_snapshot.home, "user_home", lambda: tmp_path)
    monkeypatch.setattr(source_snapshot, "_local_appdata", lambda: appdata)
    monkeypatch.setattr(source_snapshot, "validate_storage", lambda base, protected: base.resolve(strict=True))
    made = source_snapshot.private_namespace({}, "test-")
    descriptor = _security(made)
    acl = descriptor.GetSecurityDescriptorDacl()
    assert [acl.GetAce(index)[-1] for index in range(acl.GetAceCount())] == [_user()]
    assert descriptor.GetSecurityDescriptorOwner() == _user()
    assert private_path.problem(made) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows permissions")
def test_workspace_namespace_refuses_existing_link(tmp_path, monkeypatch):
    import subprocess

    from poolhouse.activity import source_snapshot

    temp = tmp_path / "Temp"
    temp.mkdir()
    target = tmp_path / "elsewhere"
    target.mkdir()
    appdata = tmp_path / "AppData" / "Local"
    appdata.mkdir(parents=True)
    monkeypatch.setattr(source_snapshot.home, "user_home", lambda: tmp_path)
    monkeypatch.setattr(source_snapshot, "_local_appdata", lambda: appdata)
    link = appdata / "PoolhouseWorkspaces"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
    assert made.returncode == 0, made.stderr
    monkeypatch.setattr(source_snapshot.tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(source_snapshot, "validate_storage", lambda base, protected: base.resolve(strict=True))
    with pytest.raises(ValueError, match="reparse"):
        source_snapshot.private_namespace({}, "test-")


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Git")
def test_snapshot_finds_system_git_without_searching_path(monkeypatch):
    from poolhouse.activity import source_snapshot

    monkeypatch.setattr(source_snapshot.shutil, "which", lambda *a, **kw: pytest.fail("searched PATH"))
    git = source_snapshot.actual_git()
    assert git.is_file() and git.name.lower() == "git.exe"


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_session_folder_made_with_the_unix_mode_is_narrowed_to_this_account(tmp_path):
    folder = tmp_path / "client"
    folder.mkdir(mode=0o700)
    assert problem(folder)  # the system and administrator grants, none by name
    assert credentials._directory(folder) == folder
    assert problem(folder) == ""


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows file permissions")
def test_a_session_folder_another_account_can_write_is_still_refused(tmp_path):
    folder = tmp_path / "client"
    folder.mkdir()
    subprocess.run(["icacls", str(folder), "/grant", "*S-1-1-0:(OI)(CI)M"], check=True, capture_output=True)
    with pytest.raises(ValueError, match="private session directory"):
        credentials._directory(folder)
