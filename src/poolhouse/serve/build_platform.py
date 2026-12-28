"""What this machine can build llama.cpp with, and the small facts every build step needs:
the server binary's name, whether a compiler or Vulkan is here, cmake's flags, a flat
install copied into place, and the architectures a checkout's own source reads."""

from __future__ import annotations

import contextlib
import os
import platform
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from poolhouse import files, net, provision, safelaunch
from poolhouse.http import ServerError
from poolhouse.serve.binary import MAINLINE, child_env, is_windows

__all__ = ["arches_at", "arches_from_source", "arches_in", "can_build_from_source", "cmake_flags", "cmake_program", "copy_flat",
           "now_iso", "nvidia_available", "recorded_arches", "server_name", "verify_libraries", "version_of", "vulkan_available"]

# `LLM_ARCH_QWEN4EXP, "qwen4exp"` -- every architecture name llama.cpp's own source reads,
# read straight out of the enum-to-string table rather than kept as a separate list. A name
# is whatever stands between the quotes (`muse-glimmer`, `ernie4_5-moe`); UNKNOWN's is a placeholder.
_ARCH_NAME = re.compile(r'LLM_ARCH_(?!UNKNOWN\b)\w+,\s*"([^"]+)"')


def recorded_arches(build: Path) -> set[str] | None:
    """The architectures ``build``'s own ``BUILD.json`` recorded; empty when it records none.

    An ``arches`` list is short (it was read without the hyphenated names), so it is read again from the source at the build's
    own commit and recorded as ``architectures``. ``None`` when that source cannot be read now: nothing is known either way."""
    record = build / "BUILD.json"
    info = files.read_json(record, {})
    if not isinstance(info, dict):
        return set()
    if "arches" not in info:
        return set(info.get("architectures") or [])
    found = arches_at(str(info.get("commit") or ""), repo=str(info.get("repo") or MAINLINE))
    if not found:
        return None
    del info["arches"]
    info["architectures"] = sorted(found)
    with contextlib.suppress(OSError):   # an unwritable record is read again next time
        files.write_json(record, info)
    return found


def server_name() -> str:
    return "llama-server.exe" if is_windows() else "llama-server"


def cmake_program(found: str | None = None) -> str:
    """``found`` or the ``cmake`` on PATH; with neither, the one of the ``llama-build`` extra, installed first. Raises
    `provision.Unavailable` when none can be had."""
    if here := found or safelaunch.which("cmake"):
        return here
    package = provision.module("cmake", "llama-build")
    return str(Path(package.CMAKE_BIN_DIR) / ("cmake.exe" if is_windows() else "cmake"))


def nvidia_available() -> bool:
    """Whether an NVIDIA driver is installed: a prebuilt CUDA release needs the driver and its own runtime DLLs, never the CUDA
    compiler (`nvcc`), which only a source build needs."""
    return safelaunch.which("nvidia-smi") is not None


def vulkan_available() -> bool:
    return bool(os.environ.get("VULKAN_SDK")) or safelaunch.which("vulkaninfo") is not None


def can_build_from_source() -> bool:
    """Whether this machine has a compiler at all -- the source path needs one, the release
    path does not, and a machine with neither should not be told to try compiling."""
    if safelaunch.which("cmake") is None:
        return False
    if platform.system() == "Windows":
        return any(safelaunch.which(c) for c in ("cl", "gcc", "clang"))
    return any(safelaunch.which(c) for c in ("cc", "gcc", "clang"))


def cmake_flags() -> list[str]:
    """Which GPU backend to build, decided the same way on every platform: a CUDA compiler
    beats a Vulkan SDK beats neither. Metal is unconditional on macOS -- every Mac since the
    architecture this reads GGUF for has one. The build never downloads llama.cpp's web page:
    upstream's step takes whatever its bucket holds then, which nothing here pins."""
    fetched_nothing = ["-DLLAMA_USE_PREBUILT_UI=OFF"]
    if platform.system() == "Darwin":
        return [*fetched_nothing, "-DGGML_METAL=ON", "-DLLAMA_CURL=ON"]
    if safelaunch.which("nvcc"):
        return [*fetched_nothing, "-DGGML_CUDA=ON"]
    if vulkan_available():
        return [*fetched_nothing, "-DGGML_VULKAN=ON"]
    return fetched_nothing


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


LIB_GLOBS = ("lib*.dylib", "lib*.so", "*.dll")


def copy_flat(src_dir: Path, dest: Path) -> list[str]:
    """The server binary and every library beside it, flattened into ``dest`` -- the same
    shape as the hand-built ``~/.local/llama-next`` this replaces, so `child_env` finds the
    libraries by putting the binary's own directory on PATH."""
    copied: list[str] = []
    seen: set[str] = set()
    for pattern in (server_name(), *LIB_GLOBS):
        for item in sorted(src_dir.glob(pattern)):
            if item.name in seen:
                continue
            seen.add(item.name)
            target = dest / item.name
            if target.exists() or target.is_symlink():
                target.unlink()
            if item.is_symlink():
                target.symlink_to(item.readlink())
            else:
                shutil.copy2(item, target)
            copied.append(item.name)
    return copied


def version_of(binary: Path) -> str:
    try:
        done = subprocess.run([str(binary), "--version"], capture_output=True, text=True,
                              timeout=20, env=child_env(binary))
    except (OSError, subprocess.SubprocessError):
        return ""
    text = ((done.stdout or "") + (done.stderr or "")).strip()
    lines = text.splitlines()
    return next((ln for ln in lines if ln.startswith("version")), lines[0] if lines else "")


def arches_at(ref: str, *, repo: str = MAINLINE) -> set[str]:
    """Every architecture name ``repo``'s source reads at ``ref``; empty when it cannot be read."""
    url = f"https://raw.githubusercontent.com/{repo}/{ref}/src/llama-arch.cpp"
    try:
        reply = net.default().get(url, net.Ask(purpose="llama.cpp source", max_bytes=8 << 20))
    except (ServerError, OSError, ValueError):
        return set()
    return arches_in(reply.body.decode("utf-8", errors="replace")) if reply.status < 400 else set()


def arches_from_source(source: Path) -> set[str]:
    """Every architecture name master's own source reads, for ``--check`` to compare against."""
    arch_file = source / "src" / "llama-arch.cpp"
    if not arch_file.is_file():
        return set()
    return arches_in(arch_file.read_text(encoding="utf-8", errors="replace"))


def arches_in(source: str) -> set[str]:
    """Every architecture name the text of ``llama-arch.cpp`` reads."""
    return set(_ARCH_NAME.findall(source))


def verify_libraries(root: Path, names, environment: dict[str, str]) -> None:
    """Reject dependency paths outside the verified provider and operating-system libraries."""
    for name in names:
        if name == 'LICENSE':
            continue
        done = subprocess.run(['/usr/bin/otool', '-l', str(root / name)], env=environment,
                              capture_output=True, text=True, check=True)
        command = ''
        for line in done.stdout.splitlines():
            fields = line.split()
            if fields[:1] == ['cmd']:
                command = fields[1]
                if command == 'LC_DYLD_ENVIRONMENT':
                    raise ValueError('The Bonsai runtime embeds a dynamic loader override')
            if fields[:1] not in (['name'], ['path']):
                continue
            if command not in ('LC_LOAD_DYLIB', 'LC_LOAD_WEAK_DYLIB', 'LC_REEXPORT_DYLIB',
                               'LC_LOAD_UPWARD_DYLIB', 'LC_RPATH'):
                continue
            value = fields[1]
            if '..' in value.split('/'):
                raise ValueError('The Bonsai runtime names an unverified dynamic library location')
            if value.startswith(('/usr/lib/', '/System/Library/')):
                continue
            if command == 'LC_RPATH' and value in ('@loader_path', '@executable_path'):
                continue
            head, separator, relative = value.partition('/')
            if (command != 'LC_RPATH' and separator and head in ('@rpath', '@loader_path', '@executable_path')
                    and relative in names):
                continue
            raise ValueError('The Bonsai runtime names an unverified dynamic library location')

