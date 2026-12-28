"""The account's own home and roots, which the environment does not move.

`account_home` and `account_roots` are what the system records for this account, and `guarded`
names what a person owns and an agent must not redirect. `poolhouse.home` names the paths the
environment may move.
"""

from __future__ import annotations

import contextlib
import contextvars
import ctypes
import os
import sys
import uuid
from pathlib import Path

from poolhouse import home

if os.name == "posix":
    import pwd

__all__ = ["account_home", "account_roots", "guarded", "real_roots", "under_test", "using_real_roots"]


def account_roots() -> tuple[Path, Path]:
    """Return the actual account's default state and cache roots, whatever ``HOME`` or ``USERPROFILE`` say."""
    account = account_home()
    return account / home.DEFAULT_NAME, account / ".cache" / home.CACHE_NAME


def account_home() -> Path:
    """The home directory the system records for this account, whatever ``HOME`` or ``USERPROFILE`` say. Android records none for an app's
    account, and there it is ``HOME``: the folder of its own files the app starts Python with."""
    if sys.platform == "android":
        return home.user_home().resolve()
    if os.name == "posix":
        return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    profile = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("5e6c858f-0e22-4760-9afe-ea3317b67173").bytes_le)  # FOLDERID_Profile
    found = ctypes.c_wchar_p()
    status = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(profile), 0, None, ctypes.byref(found))
    if status:
        raise OSError(f"the account's home directory lookup failed: {status}")
    try:
        return Path(found.value).resolve()
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)


def under_test() -> bool:
    """Whether this process is a test run: the one place a root may be redirected for what a person owns (`guarded`)."""
    return "pytest" in sys.modules or "_pytest" in sys.modules


_REAL: contextvars.ContextVar[bool] = contextvars.ContextVar("poolhouse_real_roots", default=False)


class _RealRoots(contextlib.ContextDecorator):
    """Within the block or the decorated function, `guarded` names the account's own roots and not the ones the environment moves (a test run
    keeps its own). The launch gate, the project policy and the node's attestation of who is asking run inside it."""

    def _recreate_cm(self) -> _RealRoots:
        return _RealRoots()

    def __enter__(self) -> _RealRoots:
        self._token = _REAL.set(True)
        return self

    def __exit__(self, *_ignored: object) -> None:
        _REAL.reset(self._token)


using_real_roots = _RealRoots
real_roots = _RealRoots()


def guarded(*parts: str) -> Path:
    """A path under the root of what a person owns and an agent must not redirect: the authority registry, its audit log, the project policies
    and the node's state. Everything else asks `poolhouse.home.state`, which the environment may move. Within `using_real_roots` (the launch
    gate and what it reads) it is the account's own state root (the account's home from the password database, whatever ``HOME`` or
    ``POOLHOUSE_HOME`` say), and the state root of the environment only in a test run, so a test keeps its own isolated state."""
    if _REAL.get() and not under_test():
        return account_roots()[0].joinpath(*parts)
    return home.state(*parts)
