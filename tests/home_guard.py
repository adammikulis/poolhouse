"""The home a test sees is temporary on every platform, and no test writes where the account's services are defined.

POSIX reads ``HOME``. Windows reads ``USERPROFILE`` for ``Path.home()`` and ``~``, and ``APPDATA`` and ``LOCALAPPDATA`` for what a program
keeps of an account, so setting ``HOME`` alone leaves a Windows test writing into the real account.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from poolhouse import home

SERVICES = (".config/systemd/user", "Library/LaunchAgents", "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup")
"""The folders of an account's home that start programs: systemd user units, launch agents and the Windows Startup folder."""
FOLLOW_HOME = (("USERPROFILE", ()), ("APPDATA", ("AppData", "Roaming")), ("LOCALAPPDATA", ("AppData", "Local")))
"""The Windows variables that name the home or a folder below it."""
TOOL_HOMES = (("RUSTUP_HOME", "USERPROFILE", (".rustup",)), ("CARGO_HOME", "USERPROFILE", (".cargo",)),
              ("UV_CACHE_DIR", "LOCALAPPDATA", ("uv", "cache")), ("UV_PYTHON_INSTALL_DIR", "APPDATA", ("uv", "python")),
              ("PIP_CACHE_DIR", "LOCALAPPDATA", ("pip", "Cache")), ("npm_config_cache", "LOCALAPPDATA", ("npm-cache",)))
"""What installed tools find below a variable of `FOLLOW_HOME` on Windows: the tool's variable, what it defaults below, and where."""
ACCOUNT = home.account_home()
"""The account's own home, whatever the environment says; read before anything moves it."""


def move_home(mp: pytest.MonkeyPatch, away: Path) -> None:
    """Make ``away`` the home for as long as ``mp`` holds. On Windows every later ``monkeypatch.setenv("HOME", ...)`` moves the variables
    of `FOLLOW_HOME` with it, so a test names its home once for every platform. The toolchains of `TOOL_HOMES` stay where they were:
    a run builds with the account's installed ones."""
    if os.name == "nt":
        for name, base, below in TOOL_HOMES:
            if not os.environ.get(name):
                root = ACCOUNT if base == "USERPROFILE" else Path(os.environ.get(base) or ACCOUNT / "AppData" / dict(FOLLOW_HOME)[base][-1])
                mp.setenv(name, str(root.joinpath(*below)))
        set_one = pytest.MonkeyPatch.setenv

        def setenv(self, name, value, prepend=None):
            set_one(self, name, value, prepend)
            if name == "HOME":
                for other, below in FOLLOW_HOME:
                    set_one(self, other, str(Path(os.environ["HOME"], *below)))

        mp.setattr(pytest.MonkeyPatch, "setenv", setenv)
    mp.setenv("HOME", str(away))


def service_files(account: Path) -> dict[str, tuple[int, int]]:
    """Poolhouse's files in the service folders of ``account``: path to modification time and size."""
    found = {}
    for folder in SERVICES:
        try:
            with os.scandir(account / folder) as entries:
                for entry in entries:
                    if "poolhouse" in entry.name:
                        held = entry.stat(follow_symlinks=False)
                        found[entry.path] = (held.st_mtime_ns, held.st_size)
        except OSError:
            continue
    return found


def written(before: dict, after: dict) -> list[str]:
    """The paths made, changed or removed between two `service_files`."""
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


@pytest.fixture(autouse=True)
def account_services_untouched():
    """Fails a test during which a Poolhouse file of the account's service folders was made, changed or removed."""
    before = service_files(ACCOUNT)
    yield
    if changed := written(before, service_files(ACCOUNT)):
        pytest.fail("the account's own service files changed during this test: " + ", ".join(changed), pytrace=False)
