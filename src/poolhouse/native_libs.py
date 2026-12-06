"""DLLs a Windows wheel needs and does not carry, found on the machine or copied from Python's own OpenSSL.

The ladybug wheels for Windows are built with `delvewheel --exclude libssl-3-x64.dll --exclude libcrypto-3-x64.dll`: their `_lbug`
extension imports OpenSSL 3 by those names and ships neither. Python ships the same library as `DLLs\\libcrypto-3.dll` and
`DLLs\\libssl-3.dll`, and Windows looks for an extension's dependencies only beside python.exe, in System32 and in directories added
with `os.add_dll_directory`, never on PATH. So on a machine with no OpenSSL 3 in System32 every version of the wheel (0.20.4 to 0.23.1)
fails with "DLL load failed while importing _lbug". `prepare` adds a directory that holds the DLLs under the names the wheel imports: an
OpenSSL or Git for Windows already installed, else Python's own copies, kept under the state root.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from poolhouse import home

__all__ = ["NEEDS", "directory", "prepare", "python_copy"]

OPENSSL = {"libcrypto-3-x64.dll": ("libcrypto-3.dll", "libcrypto-3-x64.dll"),
           "libssl-3-x64.dll": ("libssl-3.dll", "libssl-3-x64.dll")}
"""What the wheel imports -> the names Python's build of the same library may have (the second is the one an x64 build may use)."""

NEEDS: dict[str, tuple[str, ...]] = {"ladybug": tuple(OPENSSL)}
"""Module -> the DLLs its Windows wheel imports and does not carry."""

_ADDED: dict[Path, object] = {}   # a directory added to the DLL search path stays added while its handle lives


def _installed(roots: tuple[Path, ...]) -> list[Path]:
    """Directories of an OpenSSL or Git for Windows install under ``roots`` (the Program Files folders)."""
    found: list[Path] = []
    for root in roots:
        for tree in sorted(root.glob("OpenSSL*")):
            found += [tree / "bin", tree]
        for sub in ("ucrt64", "mingw64", "usr"):
            found.append(root / "Git" / sub / "bin")
    return found


def _holds(folder: Path, dlls: tuple[str, ...]) -> bool:
    return all((folder / dll).is_file() for dll in dlls)


def directory(dlls: tuple[str, ...], *, roots: tuple[Path, ...] | None = None) -> Path | None:
    """A directory of an OpenSSL or Git for Windows install on this machine that holds every one of ``dlls``."""
    if roots is None:
        roots = tuple(Path(p) for k in ("ProgramFiles", "ProgramW6432") if (p := os.environ.get(k)))
    return next((folder for folder in _installed(roots) if _holds(folder, dlls)), None)


def python_copy(*, prefix: Path | None = None) -> Path:
    """Python's own OpenSSL copied under the names the wheel imports (and under its own, which libssl itself imports), kept under the state
    root and made again when Python's file is a different size. `OSError` when this Python has none (not the python.org build)."""
    base = Path(prefix if prefix is not None else sys.base_prefix)
    into = home.state("runtime", "openssl")
    into.mkdir(parents=True, exist_ok=True)
    for wanted, names in OPENSSL.items():
        source = next((p for n in names for p in (base / "DLLs" / n, base / n) if p.is_file()), None)
        if source is None:
            raise OSError(f"this Python ({base}) has no {names[0]}, and no OpenSSL 3 is installed")
        for name in dict.fromkeys((wanted, source.name)):
            target = into / name
            if not target.is_file() or target.stat().st_size != source.stat().st_size:
                staged = target.with_name(target.name + ".part")
                shutil.copyfile(source, staged)
                os.replace(staged, target)
    return into


def prepare(module: str, *, platform: str | None = None, roots: tuple[Path, ...] | None = None,
            prefix: Path | None = None) -> Path | None:
    """Make ``module``'s Windows-only DLL needs loadable before it is imported; the directory added, or None when nothing was needed."""
    dlls = NEEDS.get(module)
    if not dlls or (platform or sys.platform) != "win32":
        return None
    folder = directory(dlls, roots=roots) or python_copy(prefix=prefix)
    if folder not in _ADDED:
        _ADDED[folder] = os.add_dll_directory(str(folder))
    return folder
