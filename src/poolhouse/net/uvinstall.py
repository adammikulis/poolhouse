"""Install into a virtual environment with uv's shared cache: cloned or hard-linked files, no bytecode written."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from poolhouse import safelaunch
from poolhouse.home import user_home
from poolhouse.net import packages

REDIRECTS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
KEPT = {"PIP_CONFIG_FILE", "PIP_DISABLE_PIP_VERSION_CHECK"}
PROBE_S = 30.0
"""How long a uv is given to say its version."""


def program(environment: Mapping[str, str] | None = None) -> str | None:
    """The first uv that runs, under ``environment`` and from an empty folder as an install starts it: on the search path, in the
    pyenv shims, then in an installed pyenv version itself, newest first; never one in the current directory. None when none runs:
    a pyenv shim runs the uv of the Python version its starting directory selects, so in that empty folder it may exit 127."""
    environment = dict(os.environ if environment is None else environment)
    own = user_home() / ".pyenv"
    path = environment.get("PATH", os.defpath).split(os.pathsep)
    roots = [*(Path(folder).parent for folder in path if folder and Path(folder).name == "shims"), own]
    installed = [uv for root in dict.fromkeys(roots) for uv in root.glob("versions/*/bin/uv")]
    folders = [*path, str(own / "shims"), *(str(uv.parent) for uv in sorted(installed, key=lambda uv: uv.stat().st_mtime,
                                                                           reverse=True))]
    found = (safelaunch.which("uv", folder) for folder in dict.fromkeys(folders) if folder)
    return next((tool for tool in found if tool and _runs(tool, environment)), None)


def _runs(tool: str, environment: dict[str, str]) -> bool:
    """Whether ``tool`` starts and says its version."""
    try:
        with safelaunch.empty_directory() as nowhere:
            return not subprocess.run([tool, "--version"], capture_output=True, timeout=PROBE_S, env=environment, cwd=nowhere,
                                      check=False).returncode
    except (OSError, subprocess.SubprocessError):
        return False


def link_mode() -> str:
    """Clone on macOS (copy-on-write, nothing written), hard links elsewhere."""
    return "clone" if sys.platform == "darwin" else "hardlink"


def _plain(environment: dict[str, str]) -> bool:
    """Whether nothing in the environment redirects package sources or the network; only the pip path admits those."""
    return not any(name.startswith(("UV_", "PIP_")) and name not in KEPT for name in environment) \
        and not any(environment.get(name) for name in REDIRECTS)


def install(python: Path, spec: str | Sequence[str] | Path, *, timeout: float, environment: dict[str, str],
            offline: bool = False) -> subprocess.CompletedProcess | None:
    """`uv pip install` the spec or specs into the interpreter's environment; None when no uv runs or the environment redirects
    sources. ``offline`` installs from uv's cache alone and exits non-zero when that does not hold everything. A ``spec`` that is a
    path names a requirements file with digests: exactly its releases are installed, and a file that does not match fails."""
    clean = {name: value for name, value in environment.items() if not name.startswith(("UV_", "PIP_"))}
    tool = program(clean) if _plain(environment) else None
    if tool is None:
        return None
    if isinstance(spec, Path):
        specs = ["--require-hashes", "--no-deps", "--only-binary", ":all:", "--requirement", str(spec)]
    else:
        specs = [spec] if isinstance(spec, str) else list(spec)
        for one in specs:
            if url := one.partition(" @ ")[2]:
                packages._admit(url, packages.policy.default())
    with safelaunch.empty_directory() as nowhere:
        return subprocess.run([tool, "pip", "install", "--no-config", *(["--offline"] if offline else []), "--link-mode",
                               link_mode(), "--python", safelaunch.absolute(python), *specs],
                              capture_output=True, text=True, timeout=timeout, env=clean, cwd=nowhere)
