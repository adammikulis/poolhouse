"""The AppContainer of a closed Windows box (`Policy.closed`): its profile, the programs it may read and the access entries on Poolhouse's folders.

An AppContainer with no capability reaches no network and no loopback but its own, and reads nothing its SID is not granted: the system's folders
and the installed programs grant every package, a person's folders do not. No administrator, account, driver or firewall rule is used. A box's SID is
made for one launch and its profile removed after it. A program the box runs that lives where it cannot read (a per-account install of a harness or
of Python) is copied into Poolhouse's own state, which alone gets the entry that lets a box read it; no entry is ever put on a folder of the
person's or of another program's.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
import secrets
import shutil
import tempfile
import time
from collections.abc import Collection, Iterator
from ctypes import wintypes
from pathlib import Path

from poolhouse import files

__all__ = ["CAPABILITY", "create", "delete", "freeze", "grant", "mapped", "mirror", "of", "readable", "sweep", "toolchain_capability", "unmapped"]

PREFIX = "poolhouse.box."
CAPABILITY = "poolhouseToolchain"
"""The capability every closed box holds and the copied programs grant; it is no network capability and names nothing else."""
INHERIT = 0x3   # object and container
READ, MODIFY = 0x1200A9, 0x1301BF
"""Read and execute; read, write and delete, without the right to change the list or the owner."""
_MADE: dict[str, str] = {}


def _userenv():
    return ctypes.WinDLL("userenv")


def _text(psid: ctypes.c_void_p) -> str:
    advapi = ctypes.WinDLL("advapi32")
    out = wintypes.LPWSTR()
    advapi.ConvertSidToStringSidW(psid, ctypes.byref(out))
    return out.value


def create() -> str:
    """Make the profile of a new box and return its SID; profiles of launchers that are gone are removed first."""
    sweep()
    name = f"{PREFIX}{os.getpid()}.{secrets.token_hex(8)}"
    made = ctypes.c_void_p()
    result = _userenv().CreateAppContainerProfile(name, name, name, None, 0, ctypes.byref(made))
    if result:
        raise OSError(f"the box's AppContainer could not be made (0x{result & 0xFFFFFFFF:08x})")
    sid = _text(made)
    _MADE[sid] = name
    return sid


def delete(sid: str) -> None:
    """Remove the profile of the box of ``sid`` and the folder Windows keeps for it."""
    if name := _MADE.pop(sid, ""):
        _userenv().DeleteAppContainerProfile(name)


def sweep() -> None:
    """Remove the profiles of launches whose launcher no longer runs."""
    import psutil

    with contextlib.suppress(OSError):
        for name in (each.name for each in (Path(os.environ["LOCALAPPDATA"]) / "Packages").iterdir()):
            owner = name.removeprefix(PREFIX).partition(".")[0]
            if name.startswith(PREFIX) and owner.isdigit() and not psutil.pid_exists(int(owner)):
                _userenv().DeleteAppContainerProfile(name)


def of(pid: int) -> str:
    """The AppContainer SID of the live process ``pid``; empty when it is in none."""
    kernel, advapi = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    process = kernel.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return ""
    token = wintypes.HANDLE()
    try:
        if not advapi.OpenProcessToken(wintypes.HANDLE(process), 0x8, ctypes.byref(token)):
            return ""
        found, size = ctypes.create_string_buffer(256), wintypes.DWORD()
        if not advapi.GetTokenInformation(token, 31, found, len(found), ctypes.byref(size)):   # TokenAppContainerSid
            return ""
        held = ctypes.cast(found, ctypes.POINTER(ctypes.c_void_p)).contents.value
        return _text(ctypes.c_void_p(held)) if held else ""
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(wintypes.HANDLE(process))


def mapped(folder: str) -> str:
    """A drive letter no drive has, standing for ``folder`` in this logon session until `unmapped`. A box reads no folder above the ones it is
    granted, so a shell or git that looked there would stop; at a drive's root there is nothing above."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    used = kernel.GetLogicalDrives()
    free = [chr(65 + at) for at in range(3, 26) if not used >> at & 1]
    if not free:
        raise OSError("no drive letter is free for the box")
    letter = f"{free[secrets.randbelow(len(free))]}:"
    if not kernel.DefineDosDeviceW(0, letter, folder):
        raise ctypes.WinError(ctypes.get_last_error())
    return letter


def unmapped(letter: str, folder: str) -> None:
    ctypes.WinDLL("kernel32").DefineDosDeviceW(0x2 | 0x4, letter, folder)   # DDD_REMOVE_DEFINITION, DDD_EXACT_MATCH_ON_REMOVE


def toolchain_capability() -> str:
    """The SID of `CAPABILITY`, as Windows derives it from the name."""
    base = ctypes.WinDLL("kernelbase", use_last_error=True)
    groups, group_count, sids, count = (ctypes.POINTER(ctypes.c_void_p)(), wintypes.DWORD(), ctypes.POINTER(ctypes.c_void_p)(), wintypes.DWORD())
    if not base.DeriveCapabilitySidsFromName(CAPABILITY, ctypes.byref(groups), ctypes.byref(group_count), ctypes.byref(sids), ctypes.byref(count)):
        raise OSError("Windows could not name the box's capability")
    return _text(ctypes.c_void_p(sids[0]))


def grant(path: str, sid: str, *, write: bool = False) -> None:
    """Add an entry for ``sid`` to the list of ``path``, which what is in it takes; ``path`` is Poolhouse's own."""
    import win32security as security

    held = security.GetNamedSecurityInfo(path, security.SE_FILE_OBJECT, security.DACL_SECURITY_INFORMATION)
    acl = held.GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAceEx(security.ACL_REVISION_DS, _flags(path), MODIFY if write else READ, security.ConvertStringSidToSid(sid))
    _set(path, held, acl)


def freeze(path: str, sid: str) -> None:
    """Leave ``sid`` only the reading of ``path`` and of what is in it, whatever a folder above grants. An AppContainer is held by what a list
    allows alone: measured, neither a mandatory label nor an entry that denies stops it, so the list stops taking the folder's above and names
    the box for reading only."""
    import win32security as security

    held = security.GetNamedSecurityInfo(path, security.SE_FILE_OBJECT, security.DACL_SECURITY_INFORMATION)
    old = held.GetSecurityDescriptorDacl()
    box = security.ConvertStringSidToSid(sid)
    acl = security.ACL()
    for at in range(old.GetAceCount()):
        (kind, flags), mask, who = old.GetAce(at)[:3]
        if security.ConvertSidToStringSid(who) != sid:
            add = acl.AddAccessDeniedAceEx if kind == security.ACCESS_DENIED_ACE_TYPE else acl.AddAccessAllowedAceEx
            add(security.ACL_REVISION_DS, flags & ~security.INHERITED_ACE, mask, who)
    acl.AddAccessAllowedAceEx(security.ACL_REVISION_DS, _flags(path), READ, box)
    _set(path, held, acl, protect=True)


def _flags(path: str) -> int:
    return INHERIT if Path(path).is_dir() else 0


def _set(path: str, held, acl, *, protect: bool = False) -> None:
    import win32security as security

    protected = protect or held.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED
    security.SetNamedSecurityInfo(path, security.SE_FILE_OBJECT,
                                  security.DACL_SECURITY_INFORMATION | (security.PROTECTED_DACL_SECURITY_INFORMATION if protected else 0),
                                  None, None, acl, None)


def readable(path: str) -> bool:
    """Whether every box already reads ``path``: Windows grants its own folder and the installed programs to every package."""
    roots = (os.environ.get(name, "") for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"))
    where = os.path.normcase(os.path.realpath(path))
    return any(root and where.startswith(os.path.normcase(root).rstrip("\\") + os.sep) for root in roots)


def _within(root: Path, folders: Collection[str] | None = None) -> Iterator[Path]:
    """What of the tree ``root`` a copy of it holds: its folders and files, without caches and without a link or junction that leads out of it or
    back to a folder around itself. With ``folders``, of the folders at the top only these, and no file there whose name starts with a dot."""
    inside = os.path.normcase(os.path.realpath(root)) + os.sep

    def walk(folder: Path) -> Iterator[Path]:
        here = os.path.normcase(os.path.realpath(folder)) + os.sep
        for path in sorted(folder.iterdir()):
            if path.is_symlink() or os.path.isjunction(path):
                target = os.path.normcase(os.path.realpath(path)) + os.sep
                if not target.startswith(inside) or here.startswith(target):
                    continue
            top = folders is not None and folder == root
            if path.is_dir():
                if path.name != "__pycache__" and not (top and path.name not in folders):
                    yield path
                    yield from walk(path)
            elif path.suffix != ".pyc" and not (top and path.name.startswith(".")):
                yield path

    return walk(root)


def _stamp(source: Path, held: list[Path]) -> str:
    """What names a program's version: each file's place, size and change time."""
    digest = hashlib.sha256(str(source).encode())
    for each in [source] if source.is_file() else [each for each in held if each.is_file()]:
        info = each.stat()
        digest.update(f"{each.relative_to(source) if each != source else ''}:{info.st_size}:{info.st_mtime_ns}".encode())
    return digest.hexdigest()[:24]


def mirror(source: str, root: str, label: object = None, folders: Collection[str] | None = None) -> str:
    """``source``, a program's file or tree, as a path every box reads: itself where Windows already grants it, else a copy under ``root``, a folder
    of Poolhouse's state, made once for each version. ``label`` is called on the new folder before anything is put in it; ``folders`` as `_within`."""
    real = Path(os.path.realpath(source))
    if readable(str(real)):
        return str(real)
    held = [] if real.is_file() else list(_within(real, folders))
    made = Path(root) / _stamp(real, held)
    place = made / real.name
    if place.exists():
        return str(place)
    Path(root).mkdir(parents=True, exist_ok=True)
    building = Path(tempfile.mkdtemp(prefix="copying-", dir=root))
    try:
        if label is not None:
            label(str(building))
        grant(str(building), toolchain_capability())
        if real.is_file():
            shutil.copyfile(real, building / real.name)
        else:
            (building / real.name).mkdir()
            for each in held:   # a folder comes before what is in it
                there = building / real.name / each.relative_to(real)
                if each.is_dir():
                    there.mkdir()
                else:
                    shutil.copyfile(each, there)
        _put(building, made)
    finally:
        if building.exists():
            shutil.rmtree(building, ignore_errors=True)
    if not place.exists():
        raise OSError(f"the box's copy of {real.name} could not be made")
    _prune(Path(root), real.name)
    return str(place)


def _put(building: Path, made: Path, seconds: float = 60.0) -> None:
    """Give a finished copy its name. Another launch may have made it meanwhile; a scanner that still reads a new program refuses the rename for a
    moment, so it is tried again."""
    deadline = time.monotonic() + seconds
    while not made.exists():
        try:
            files.promote_new(building, made)
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


def _prune(root: Path, name: str) -> None:
    """Keep the two newest copies of ``name`` under ``root``; a copy a running box still uses is left where Windows refuses its removal."""
    copies = sorted((each for each in root.iterdir() if (each / name).exists()), key=lambda each: each.stat().st_mtime_ns, reverse=True)
    for old in copies[2:]:
        shutil.rmtree(old, ignore_errors=True)
