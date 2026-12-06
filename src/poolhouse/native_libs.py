"""DLLs a Windows wheel needs and does not carry, found on the machine or fetched once into Poolhouse's state.

The ladybug wheels for Windows are built with `delvewheel --exclude libssl-3-x64.dll --exclude libcrypto-3-x64.dll`: their `_lbug`
extension imports OpenSSL 3 by those names and ships neither. Python's own OpenSSL is named `libcrypto-3.dll`, and Windows looks for an
extension's dependencies only beside python.exe, in System32 and in directories added with `os.add_dll_directory`, never on PATH. So on
a machine with no OpenSSL 3 in System32 every version of the wheel (0.20.4 to 0.23.1) fails with "DLL load failed while importing
_lbug". `prepare` adds a directory that holds the DLLs: an OpenSSL or Git for Windows already installed, else a pinned build kept under
the state root.
"""

from __future__ import annotations

import hashlib
import os
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from poolhouse import home

__all__ = ["OPENSSL", "NEEDS", "Pinned", "directory", "prepare"]


@dataclass(frozen=True, slots=True)
class Pinned:
    """A zip fetched by name and checked against ``sha256``, of which ``members`` are kept (zip path -> file name)."""

    name: str
    url: str
    sha256: str
    size: int
    members: tuple[str, ...]


OPENSSL = Pinned(
    name="openssl-3.5.4",
    url="https://download.firedaemon.com/FireDaemon-OpenSSL/openssl-3.5.4.zip",
    sha256="78d73d02ddd56514da45769bf0694871306b219099a756a45459fcaa3dfa35a6",
    size=42103007,
    members=("x64/bin/libcrypto-3-x64.dll", "x64/bin/libssl-3-x64.dll"),
)
"""OpenSSL 3.5.4 for x64 Windows (the FireDaemon build, signed); its DLLs are named as the ladybug extension imports them."""

NEEDS: dict[str, tuple[str, ...]] = {"ladybug": tuple(Path(m).name for m in OPENSSL.members)}
"""Module -> the DLLs its Windows wheel imports and does not carry."""

_ADDED: dict[Path, object] = {}   # a directory added to the DLL search path stays added while its handle lives
Fetch = Callable[[Pinned, Path], None]


def _installed(roots: tuple[Path, ...]) -> list[Path]:
    """Directories of an OpenSSL or Git for Windows install under ``roots`` (the Program Files folders)."""
    found: list[Path] = []
    for root in roots:
        for tree in sorted(root.glob("OpenSSL*")):
            found += [tree / "bin", tree]
        for sub in ("ucrt64", "mingw64", "usr"):
            found.append(root / "Git" / sub / "bin")
    return found


def _kept(pin: Pinned) -> Path:
    return home.state("runtime", pin.name)


def _holds(folder: Path, dlls: tuple[str, ...]) -> bool:
    return all((folder / dll).is_file() for dll in dlls)


def directory(dlls: tuple[str, ...], *, roots: tuple[Path, ...] | None = None) -> Path | None:
    """A directory that holds every one of ``dlls``: the pinned build already kept, else one installed on this machine."""
    if roots is None:
        roots = tuple(Path(p) for k in ("ProgramFiles", "ProgramW6432") if (p := os.environ.get(k)))
    for folder in [_kept(OPENSSL), *_installed(roots)]:
        if _holds(folder, dlls):
            return folder
    return None


def _download(pin: Pinned, dest: Path) -> None:
    from poolhouse import net  # the pinned digest is the check; the host is not a trust decision here
    net.download(pin.url, dest, net.Want(sha256=pin.sha256, require_digest=True, pinned=True, size=pin.size,
                                         max_bytes=pin.size * 2, purpose=f"{pin.name} download", admit=False),
                 pipeline=net.default())


def keep(pin: Pinned, fetch: Fetch = _download) -> Path:
    """The pinned build's DLLs under the state root, fetched and unpacked when they are not there. `OSError` when the zip is not the pinned one."""
    folder = _kept(pin)
    if _holds(folder, tuple(Path(m).name for m in pin.members)):
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / f"{pin.name}.zip"
    try:
        fetch(pin, archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != pin.sha256:
            raise OSError(f"{pin.name}: the file fetched is not the pinned one")
        with zipfile.ZipFile(archive) as zf:
            for member in pin.members:
                target = folder / Path(member).name
                staged = target.with_name(target.name + ".part")
                staged.write_bytes(zf.read(member))
                os.replace(staged, target)
    finally:
        archive.unlink(missing_ok=True)
        archive.with_name(archive.name + ".provenance.json").unlink(missing_ok=True)
    return folder


def prepare(module: str, *, platform: str | None = None, roots: tuple[Path, ...] | None = None,
            fetch: Fetch = _download) -> Path | None:
    """Make ``module``'s Windows-only DLL needs loadable before it is imported; the directory added, or None when nothing was needed."""
    dlls = NEEDS.get(module)
    if not dlls or (platform or sys.platform) != "win32":
        return None
    folder = directory(dlls, roots=roots) or keep(OPENSSL, fetch)
    if folder not in _ADDED:
        _ADDED[folder] = os.add_dll_directory(str(folder))
    return folder
