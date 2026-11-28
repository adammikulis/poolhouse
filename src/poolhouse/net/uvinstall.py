"""Install into a virtual environment with uv's shared cache: cloned or hard-linked files, no bytecode written."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import safelaunch
from poolhouse.home import user_home
from poolhouse.net import packages

REDIRECTS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
KEPT = {"PIP_CONFIG_FILE", "PIP_DISABLE_PIP_VERSION_CHECK"}


@dataclass(frozen=True, slots=True)
class Editable:
    """A local source directory to install editable, replacing a copy of its distribution, with no dependency resolved or
    installed."""

    source: Path


def program(path: str | None = None) -> str | None:
    """The uv executable on the search path or in the pyenv shims, never one in the current directory, or None. A pyenv shim
    runs the uv of the Python version its starting directory selects, which in the empty directory an install starts in may be
    none, so in its place comes the newest uv an installed version holds."""
    found = safelaunch.which("uv", path) or safelaunch.which("uv", str(user_home() / ".pyenv" / "shims"))
    shims = Path(found).parent if found else None
    if os.name == "nt" or shims is None or shims.name != "shims" or not (shims.parent / "versions").is_dir():
        return found
    own = [each for each in shims.parent.glob("versions/*/bin/uv") if os.access(each, os.X_OK)]
    return str(max(own, key=lambda each: each.stat().st_mtime)) if own else None


def link_mode() -> str:
    """Clone on macOS (copy-on-write, nothing written), hard links elsewhere."""
    return "clone" if sys.platform == "darwin" else "hardlink"


def _plain(environment: dict[str, str]) -> bool:
    """Whether nothing in the environment redirects package sources or the network; only the pip path admits those."""
    return not any(name.startswith(("UV_", "PIP_")) and name not in KEPT for name in environment) \
        and not any(environment.get(name) for name in REDIRECTS)


def install(python: Path, spec: str | Sequence[str] | Path | Editable, *, timeout: float, environment: dict[str, str],
            offline: bool = False) -> subprocess.CompletedProcess | None:
    """`uv pip install` the spec or specs into the interpreter's environment; None when uv is missing or the environment redirects
    sources. ``offline`` installs from uv's cache alone and exits non-zero when that does not hold everything. A ``spec`` that is a
    path names a requirements file with digests: exactly its releases are installed, and a file that does not match fails."""
    tool = program(environment.get("PATH"))
    if tool is None or not _plain(environment):
        return None
    if isinstance(spec, Path):
        specs = ["--require-hashes", "--no-deps", "--only-binary", ":all:", "--requirement", str(spec)]
    elif isinstance(spec, Editable):
        specs = ["--no-deps", "--editable", str(spec.source.absolute())]
    else:
        specs = [spec] if isinstance(spec, str) else list(spec)
        for one in specs:
            if url := one.partition(" @ ")[2]:
                packages._admit(url, packages.policy.default())
    clean = {name: value for name, value in environment.items() if not name.startswith(("UV_", "PIP_"))}
    with safelaunch.empty_directory() as nowhere:
        return subprocess.run([tool, "pip", "install", "--no-config", *(["--offline"] if offline else []), "--link-mode",
                               link_mode(), "--python", safelaunch.absolute(python), *specs],
                              capture_output=True, text=True, timeout=timeout, env=clean, cwd=nowhere)
