"""Native Windows account-private file and directory permissions."""

import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or sys.platform == "win32":
    import ntsecuritycon
    import pywintypes
    import win32api
    import win32con
    import win32security

def _token(kind):
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return win32security.GetTokenInformation(token, kind)
    finally:
        token.Close()


def _user():
    return _token(win32security.TokenUser)[0]


def _owns(owner) -> bool:
    """Whether ``owner`` is this account: its user, or the owner Windows gives what this process makes, which for an elevated account is
    the Administrators group and not the user."""
    return owner in (_user(), _token(win32security.TokenOwner))


def validate(path: Path) -> None:
    """Require a plain path owned by this account before creating or restricting it."""
    path = Path.cwd() / path
    existing = None
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode)
                or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"private storage {candidate} is a Windows reparse point")
        if existing is None:
            existing = candidate
    if existing is None:
        raise ValueError("private storage ownership could not be verified")
    try:
        descriptor = win32security.GetNamedSecurityInfo(
            str(existing), win32security.SE_FILE_OBJECT, win32security.OWNER_SECURITY_INFORMATION)
    except pywintypes.error as error:
        raise ValueError("private storage ownership could not be verified") from error
    # A folder not made yet may go in one the system owns and no other account can write, which is what a user's profile folder is.
    if not _owns(descriptor.GetSecurityDescriptorOwner()) and (existing == path or storage_problem(existing, base=True)):
        raise ValueError(f"private storage {existing} belongs to another user")


def restrict(path: Path, *, take: bool = False) -> None:
    """Grant this process's account exclusive access to its own file or directory. ``take`` also names the user as the owner of what this
    process has just made, so that the same account still owns it when it next runs unelevated."""
    validate(path)
    user = _user()
    acl = win32security.ACL()
    flags = (win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE
             if path.is_dir() else 0)
    acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags,
                            ntsecuritycon.FILE_ALL_ACCESS, user)
    parts = win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION
    if take:
        parts |= win32security.OWNER_SECURITY_INFORMATION
    win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, parts, user if take else None, None, acl, None)


def _access_problem(descriptor, user) -> str:
    """Why an object with ``descriptor`` (its owner and its permissions) is not private to ``user``, or ""."""
    if not _owns(descriptor.GetSecurityDescriptorOwner()):
        return "belongs to another user"
    acl = descriptor.GetSecurityDescriptorDacl()
    if acl is None:
        return "has unrestricted Windows access"
    for index in range(acl.GetAceCount()):
        ace = acl.GetAce(index)
        if ace[0][0] != win32security.ACCESS_DENIED_ACE_TYPE and ace[-1] != user:
            return "Windows permissions grant access to another account"
    return ""


def open_private_file(path: Path, *, write: bool) -> int:
    """A file descriptor of ``path`` itself, never of what a reparse point there names, once the open handle shows one link and an object
    private to this account. ``write`` creates a missing file private from its first moment. A refused object raises ``ValueError``; a
    Windows failure, a missing file among them, raises ``OSError``."""
    if sys.platform != "win32":
        raise OSError(f"{path}: only Windows opens a file by this rule")
    import msvcrt

    import win32file

    open_itself = 0x00200000   # FILE_FLAG_OPEN_REPARSE_POINT
    access = win32con.GENERIC_READ | (win32con.GENERIC_WRITE if write else 0)
    access |= win32con.READ_CONTROL | win32con.WRITE_DAC
    try:
        user = _user()
        acl = win32security.ACL()
        acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, user)
        private = win32security.SECURITY_DESCRIPTOR()
        private.SetSecurityDescriptorDacl(1, acl, 0)
        private.SetSecurityDescriptorControl(win32security.SE_DACL_PROTECTED, win32security.SE_DACL_PROTECTED)
        attributes = pywintypes.SECURITY_ATTRIBUTES()
        attributes.SECURITY_DESCRIPTOR = private
        created = False
        try:
            handle = win32file.CreateFile(str(path), access, 0, attributes,
                                          win32con.CREATE_NEW if write else win32con.OPEN_EXISTING, open_itself, None)
            created = write
        except pywintypes.error as error:
            if not write or error.winerror not in (80, 183):   # the file is already there
                raise
            handle = win32file.CreateFile(str(path), access, 0, None, win32con.OPEN_EXISTING, open_itself, None)
        try:
            info = win32file.GetFileInformationByHandle(handle)
            if info[0] & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_DIRECTORY) or info[7] != 1:
                raise ValueError(f"private file {path} is a link or not a file")
            if created:
                win32security.SetSecurityInfo(handle, win32security.SE_FILE_OBJECT,
                                              win32security.DACL_SECURITY_INFORMATION
                                              | win32security.PROTECTED_DACL_SECURITY_INFORMATION, None, None, acl, None)
            found = _access_problem(win32security.GetSecurityInfo(
                handle, win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION), user)
            if found:
                raise ValueError(f"private file {path}: {found}")
            raw = handle.Detach()
            try:
                return msvcrt.open_osfhandle(raw, (os.O_RDWR if write else os.O_RDONLY) | os.O_BINARY)
            except OSError:
                win32file.CloseHandle(raw)
                raise
        finally:
            handle.Close()
    except pywintypes.error as error:
        raise OSError(f"{path}: {error.funcname}: {error.strerror} (Windows error {error.winerror})") from error


def problem(path: Path) -> str:
    """Describe token ownership or access grants that permit another account."""
    try:
        try:
            validate(path)
        except ValueError as error:
            return str(error)
        descriptor = win32security.GetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
        return _access_problem(descriptor, _user())
    except pywintypes.error:
        return "Windows ownership or permissions could not be verified"


_WRITE = (ntsecuritycon.FILE_WRITE_DATA | ntsecuritycon.FILE_APPEND_DATA | ntsecuritycon.FILE_WRITE_EA
          | ntsecuritycon.FILE_WRITE_ATTRIBUTES | ntsecuritycon.FILE_DELETE_CHILD | ntsecuritycon.DELETE | ntsecuritycon.WRITE_DAC
          | ntsecuritycon.WRITE_OWNER | ntsecuritycon.GENERIC_WRITE | ntsecuritycon.GENERIC_ALL) if sys.platform == "win32" else 0
_SWAP = (ntsecuritycon.FILE_DELETE_CHILD | ntsecuritycon.DELETE | ntsecuritycon.WRITE_DAC | ntsecuritycon.WRITE_OWNER
         | ntsecuritycon.GENERIC_ALL) if sys.platform == "win32" else 0
"""What lets an account that may not write a folder remove it, rename it away or take it over: remove or rename a child (the folder is
its parent's child), delete the folder, change who may use it or who owns it. Creating a name beside it is not among them."""
_SYSTEM_SIDS = ("S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")
_OWNER_RIGHTS = "S-1-3-4"
"""OWNER RIGHTS stands for the owner of the object. A folder made with mode 0o700 in Python 3.12 and later holds it, and only the
storage check accepts it, after the owner it stands for has been judged."""
_CREATOR_OWNER = "S-1-3-0"
_DENIED = (1, 6, 10, 12)
"""The ACE types that take rights away (denied, object denied, denied callback, object denied callback). Every other type is a grant."""


def _unsafe(acl, mask: int, trusted: list, *, effective_only: bool = False, creator_owner: bool = False) -> str:
    """Why ``acl`` lets a SID outside ``trusted`` hold any right of ``mask``, or "". Every ACE that is not a denial is a grant, whatever its
    type. pywin32 reads the plain, object and audit types only (callback and compound entries raise NotImplementedError), and an entry it
    cannot read is a refusal. ``effective_only`` leaves out the grants that apply to what the folder holds and not to the folder itself
    (inherit-only). ``creator_owner`` leaves out an inherit-only CREATOR OWNER entry, which is only a pattern for the owner of what is made
    in the folder, never a grant on the folder."""
    placeholder = win32security.ConvertStringSidToSid(_CREATOR_OWNER)
    for index in range(acl.GetAceCount()):
        try:
            ace = acl.GetAce(index)
            (kind, flags), rights, who = ace[0], ace[1], ace[-1]
        except (pywintypes.error, NotImplementedError, TypeError, ValueError, IndexError):
            return "has a Windows permission entry that could not be read"
        inherit_only = flags & win32security.INHERIT_ONLY_ACE
        if kind in _DENIED or (inherit_only and (effective_only or (creator_owner and who == placeholder))):
            continue
        if rights & mask and who not in trusted:
            return "Windows permissions let another account change it"
    return ""


def storage_problem(path: Path, *, base: bool = False) -> str:
    """Describe a folder of a storage's ancestry that another account could swap for its own.

    The Windows form of the ancestry rule (owned by root or the user, no group or other write). ``base`` is the storage folder itself:
    its owner may be this account or the system, and no other account may write it, whoever owns it. A folder above it that this account
    owns is held to the same rule. A folder above it that the system, the administrators or the installer own is the system's own (the
    drive root, the Users folder): it may grant others the right to create names beside it, but not to remove it, rename it away, change
    its permissions or take it over, and nothing it grants only to what it holds counts."""
    try:
        descriptor = win32security.GetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
        user, owner = _user(), descriptor.GetSecurityDescriptorOwner()
        system = [win32security.ConvertStringSidToSid(sid) for sid in _SYSTEM_SIDS]
        acl = descriptor.GetSecurityDescriptorDacl()
        if acl is None:
            return "has unrestricted Windows access"
        trusted = [user, *system, win32security.ConvertStringSidToSid(_OWNER_RIGHTS)]
        if owner in system and not base:
            volume_root = path.parent == path   # a volume cannot be deleted
            return _unsafe(acl, _SWAP & ~ntsecuritycon.DELETE if volume_root else _SWAP, trusted, effective_only=True)
        if owner != user and owner not in system:
            return "belongs to another user"
        return _unsafe(acl, _WRITE, trusted, creator_owner=True)
    except pywintypes.error:
        return "Windows ownership or permissions could not be verified"


def launcher_problem(path: Path) -> str:
    """Describe a launcher this account does not own or that another account could change.

    The Windows form of the Unix rule (owned by the user, no group or other write): other accounts may read and run it,
    and the system and administrator accounts keep the access they always have, but no one else may write it."""
    try:
        descriptor = win32security.GetNamedSecurityInfo(
            str(path), win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION)
        user = _user()
        if descriptor.GetSecurityDescriptorOwner() != user:
            return "belongs to another user"
        acl = descriptor.GetSecurityDescriptorDacl()
        if acl is None:
            return "has unrestricted Windows access"
        trusted = [user, *(win32security.ConvertStringSidToSid(sid) for sid in _SYSTEM_SIDS)]
        return _unsafe(acl, _WRITE, trusted)
    except pywintypes.error:
        return "Windows ownership or permissions could not be verified"
