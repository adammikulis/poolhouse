"""The Codex a launch uses when this device has none, at one pinned release: data for `poolhouse.pinned_tool`, which fetches it.

It is kept under the state root (``tools/codex/<VERSION>/``). A ``codex`` on PATH is the person's own and is used as it is.
"""

from __future__ import annotations

import platform
from pathlib import Path

from poolhouse import home, pinned_tool, platform as host

__all__ = ["ASSETS", "REPO", "VERSION", "kept", "tool"]

REPO = "openai/codex"
VERSION = "rust-v0.167.0"
"""The release tag fetched: the config format `poolhouse.codex` writes was used with it."""
RELEASE = f"https://api.github.com/repos/{REPO}/releases/tags/"
ASSETS = {
    ("Darwin", "arm64"): ("codex-aarch64-apple-darwin", ".tar.gz",
                          "4b22a2a971be2791c3e31f912f3e77a88ebd64a65812a7289ccba65dd6425fe9"),
    ("Darwin", "x64"): ("codex-x86_64-apple-darwin", ".tar.gz",
                        "d8eb4a865a0b17319cde10347523e5bab0978d01725b39f4a639f40905e01221"),
    ("Windows", "arm64"): ("codex-aarch64-pc-windows-msvc.exe", ".zip",
                           "c437e561e756477c5cbef0e8f99d17761cc59ef87ca5567f2a00a8964ec131cf"),
    ("Windows", "x64"): ("codex-x86_64-pc-windows-msvc.exe", ".zip",
                         "94b51ca84648a6923784ef71f06e2feb1e10796ddb3f5d033ccb0fbe8daa2f16"),
}
"""Per system and processor: the binary's name inside the asset, the asset's extension and the asset's sha256."""


def _target() -> Path:
    return home.state("tools", "codex", VERSION, "codex.exe" if platform.system() == "Windows" else "codex")


def kept() -> str:
    """The pinned binary when it is kept here, else ''."""
    return str(_target()) if _target().is_file() else ""


def _programs() -> list[pinned_tool.Program]:
    found = ASSETS.get((platform.system(), host.arch()))
    if found is None:
        raise pinned_tool.InstallFailed(f"no Codex release is pinned for {platform.system()} {platform.machine()}")
    member, extension, digest = found
    return [pinned_tool.Program(f"{RELEASE}{VERSION}", member + extension, member, _target(), digest)]


def tool() -> pinned_tool.Tool:
    """Codex as this machine fetches it (`pinned_tool.ensure`)."""
    return pinned_tool.Tool("Codex", VERSION, _target().parent.parent / "fetch.lock", kept, _programs)
