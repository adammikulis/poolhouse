"""The OpenCode a launch runs, at the one pinned release, with the ripgrep it needs: data for `poolhouse.pinned_tool`, which fetches it.

A launch runs the copy kept under the state root for the pinned tag (``tools/opencode/<VERSION>/bin/opencode``) and no other: an ``opencode``
on PATH never stands in for it, and a later pin names another folder, so it takes effect at the next launch. ripgrep, which OpenCode's search
tools run and would otherwise download from inside the confinement (where there is no network), is kept beside it at its own pinned release,
so the one folder a session may read and run holds both.
"""

from __future__ import annotations

import platform
from pathlib import Path

from poolhouse import home, pinned_tool, platform as host

__all__ = ["PINNED", "REPO", "RIPGREP", "VERSION", "asset_name", "kept", "ripgrep_asset_name", "tool"]

REPO = "anomalyco/opencode"
"""The project's releases (the former sst/opencode, which redirects here)."""
VERSION = "v2.4.2"
"""The one release a launch runs: its config, plugin and event formats are what `poolhouse.opencode` and the agent are written against."""
RIPGREP = "15.1.0"
"""The ripgrep release that OpenCode of `VERSION` pins for itself."""
PINNED = {
    (VERSION, "opencode-darwin-arm64.zip"):
        "d5a8c9fb4b121ebd531d9369d7ba6ce8af91c9d4d51d6685dbb4e0c7224fa5f3",
    (VERSION, "opencode-darwin-x64.zip"):
        "ea4204a75602ce4f1d2121c781a15fa3af6d1c4285cf8b6ae81f61a76deca2a2",
    (VERSION, "opencode-linux-arm64.tar.gz"):
        "bf8d18dde87224629341ff398e76c7c17216b9b406affc728b6c1a5c136abf93",
    (VERSION, "opencode-linux-x64.tar.gz"):
        "452912288f934d1771bd5bd0d8611ba3a6adc3db3ac3333c37facf373770ba66",
    (VERSION, "opencode-windows-arm64.zip"):
        "0081574c145d60fc6b0079db558ca1b071394b8ccc4549424dec0acb66706942",
    (VERSION, "opencode-windows-x64.zip"):
        "a8ab3034ca5b3ec8476e9ee73b1dc334b6d8e93edaaf224b3d2a5205e2cbfb99",
    (RIPGREP, "ripgrep-15.1.0-aarch64-apple-darwin.tar.gz"):
        "378e973289176ca0c6054054ee7f631a065874a352bf43f0fa60ef079b6ba715",
    (RIPGREP, "ripgrep-15.1.0-aarch64-pc-windows-msvc.zip"):
        "00d931fb5237c9696ca49308818edb76d8eb6fc132761cb2a1bd616b2df02f8e",
    (RIPGREP, "ripgrep-15.1.0-aarch64-unknown-linux-gnu.tar.gz"):
        "2b661c6ef508e902f388e9098d9c4c5aca72c87b55922d94abdba830b4dc885e",
    (RIPGREP, "ripgrep-15.1.0-x86_64-apple-darwin.tar.gz"):
        "64811cb24e77cac3057d6c40b63ac9becf9082eedd54ca411b475b755d334882",
    (RIPGREP, "ripgrep-15.1.0-x86_64-pc-windows-msvc.zip"):
        "124510b94b6baa3380d051fdf4650eaa80a302c876d611e9dba0b2e18d87493a",
    (RIPGREP, "ripgrep-15.1.0-x86_64-unknown-linux-musl.tar.gz"):
        "1c9297be4a084eea7ecaedf93eb03d058d6faae29bbc57ecdaf5063921491599",
}
"""The sha256 of each asset fetched, per release tag and asset name: a download that does not match, or has no row, is not installed."""
RELEASE = f"https://api.github.com/repos/{REPO}/releases/tags/"
RIPGREP_RELEASE = "https://api.github.com/repos/BurntSushi/ripgrep/releases/tags/"
RIPGREP_TARGETS = {("darwin", "arm64"): "aarch64-apple-darwin.tar.gz", ("darwin", "x64"): "x86_64-apple-darwin.tar.gz",
                   ("linux", "arm64"): "aarch64-unknown-linux-gnu.tar.gz", ("linux", "x64"): "x86_64-unknown-linux-musl.tar.gz",
                   ("windows", "arm64"): "aarch64-pc-windows-msvc.zip", ("windows", "x64"): "x86_64-pc-windows-msvc.zip"}


def _machine() -> tuple[str, str]:
    system = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}.get(platform.system(), "")
    arch = host.arch()
    if not system or not arch:
        raise pinned_tool.InstallFailed(f"no OpenCode release is built for {platform.system()} {platform.machine()}")
    return system, arch


def asset_name() -> str:
    """The release asset for this machine: ``opencode-<os>-<arch>.<zip|tar.gz>``."""
    system, arch = _machine()
    return f"opencode-{system}-{arch}." + ("tar.gz" if system == "linux" else "zip")


def ripgrep_asset_name() -> str:
    """The ripgrep release asset for this machine."""
    return f"ripgrep-{RIPGREP}-{RIPGREP_TARGETS[_machine()]}"


def _name(program: str) -> str:
    return program + ".exe" if platform.system() == "Windows" else program


def root() -> Path:
    return home.state("tools", "opencode")


def _folder() -> Path:
    return root() / VERSION / "bin"


def kept() -> str:
    """The binary of the pinned release, with its ripgrep beside it, or ''. A copy of any other release is not one."""
    found = _folder() / _name("opencode")
    return str(found) if found.is_file() and (_folder() / _name("rg")).is_file() else ""


def _pinned(tag: str, asset: str) -> str:
    if found := PINNED.get((tag, asset)):
        return found
    raise pinned_tool.InstallFailed(f"no sha256 is pinned for {asset} of {tag}, so it is not downloaded")


def _programs() -> list[pinned_tool.Program]:
    wanted = ((RELEASE, VERSION, asset_name(), "opencode"), (RIPGREP_RELEASE, RIPGREP, ripgrep_asset_name(), "rg"))
    return [pinned_tool.Program(f"{feed}{tag}", asset, _name(program), _folder() / _name(program), _pinned(tag, asset))
            for feed, tag, asset, program in wanted]


def tool() -> pinned_tool.Tool:
    """OpenCode as this machine fetches it (`pinned_tool.ensure`)."""
    return pinned_tool.Tool("OpenCode", VERSION, root() / "fetch.lock", kept, _programs)
