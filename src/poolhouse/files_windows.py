"""Windows handles the file system needs: read handles that permit atomic file replacement, and a folder held against being renamed."""

import ctypes
import os
from ctypes import wintypes
from pathlib import Path
from typing import ClassVar

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_create = _kernel.CreateFileW
_create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_create.restype = wintypes.HANDLE
_close = _kernel.CloseHandle
_close.argtypes = [wintypes.HANDLE]
_close.restype = wintypes.BOOL
_crt = ctypes.CDLL("ucrtbase", use_errno=True)
_wrap = _crt._open_osfhandle
_wrap.argtypes = [ctypes.c_ssize_t, ctypes.c_int]
_wrap.restype = ctypes.c_int
_final = _kernel.GetFinalPathNameByHandleW
_final.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
_final.restype = wintypes.DWORD
_set = _kernel.SetFileInformationByHandle
_set.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
_set.restype = wintypes.BOOL

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 1
FILE_SHARE_WRITE = 2
FILE_SHARE_DELETE = 4
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
DELETE = 0x00010000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_RENAME_INFO_EX = 22
FILE_RENAME_REPLACE_IF_EXISTS = 1
FILE_RENAME_POSIX_SEMANTICS = 2


class _Rename(ctypes.Structure):
    _fields_: ClassVar = [("flags", wintypes.DWORD), ("root", wintypes.HANDLE),
                ("length", wintypes.DWORD), ("name", wintypes.WCHAR * 1)]


def open_read(path: str, flags: int) -> int:
    """Return a read descriptor whose handle permits path replacement."""
    handle = _create(os.fsdecode(path), GENERIC_READ,
                     FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None,
                     OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if handle == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    fd = _wrap(handle, flags | os.O_BINARY)
    if fd == -1:
        _close(handle)
        raise OSError(ctypes.get_errno(), "could not wrap the file handle in a descriptor")
    return fd


FILE_READ_ATTRIBUTES = 0x80
FILE_TRAVERSE = 0x20
ERROR_SHARING_VIOLATION = 32
ERROR_NOT_FOUND = (2, 3)


def hold_directory(path: Path) -> int:
    """A handle on the folder at ``path`` that shares no deletion: while it is open the folder, and every folder above it, keeps its name. A link
    or junction is held itself and not what it points to."""
    handle = _create(str(path.absolute()), FILE_READ_ATTRIBUTES | FILE_TRAVERSE, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING,
                     FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def release(handle: int) -> None:
    """Close a handle of `hold_directory`."""
    _close(handle)


def real_name(path: Path) -> str | None:
    """The name Windows knows the thing at ``path`` by, or None where nothing is there: a short alias, or a name it reads as another, differs."""
    handle = _create(str(path.absolute()), FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None, OPEN_EXISTING,
                     FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == INVALID_HANDLE_VALUE:
        if ctypes.get_last_error() in ERROR_NOT_FOUND:
            return None
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        if not _final(handle, buffer, len(buffer), 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value.rsplit("\\", 1)[-1]
    finally:
        _close(handle)


def held_open(path: Path) -> bool:
    """Whether a process holds the file open in a way that forbids renaming, replacing or deleting it."""
    handle = _create(str(path.absolute()), DELETE, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None,
                     OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if handle == INVALID_HANDLE_VALUE:
        return ctypes.get_last_error() == ERROR_SHARING_VIOLATION
    _close(handle)
    return False


def replace(source: Path, target: Path) -> None:
    """Replace a path while existing readers retain their open file snapshots."""
    handle = _create(str(source.absolute()), DELETE,
                     FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, None,
                     OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        name = str(target.absolute()).encode("utf-16-le")
        buffer = ctypes.create_string_buffer(ctypes.sizeof(_Rename) + len(name))
        info = _Rename.from_buffer(buffer)
        info.flags = FILE_RENAME_REPLACE_IF_EXISTS | FILE_RENAME_POSIX_SEMANTICS
        info.length = len(name)
        ctypes.memmove(ctypes.addressof(buffer) + _Rename.name.offset, name, len(name))
        if not _set(handle, FILE_RENAME_INFO_EX, buffer, len(buffer)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _close(handle)
