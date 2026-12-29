"""The folders no coding session is given: a credential location, the person's home and every folder above it, Poolhouse's own state, and
(for a project) a system folder or the working copy of another coding session (docs/design-isolated-launcher.md, 8.2 and 8.3)."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

from poolhouse import accountroots, home, secretpaths
from poolhouse.activity import source_snapshot

__all__ = ["STAGE_PREFIX", "SYSTEM", "never", "project_refusal"]

STAGE_PREFIX = "poolhouse-coding-"
"""The start of the name of the private folder a coding session's working copy is kept in, under the temporary folder."""
SYSTEM = ("/bin", "/sbin", "/usr", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/boot", "/dev", "/proc", "/sys", "/System", "/Library",
          "/private/etc")
"""The operating system's own folders: a coding session reads them as the system toolchain (8.2) and never works in one."""


def _around(path: Path, roots: set[Path]) -> bool:
    """Whether ``path`` is one of ``roots``, a folder above one, or a folder inside one."""
    return any(path == root or path in root.parents or root in path.parents for root in roots)


def never(real: str) -> str:
    """Why the folder ``real`` (a resolved path) can be neither read nor worked in by any coding session, for any caller and any source: a
    credential location, the person's home or a folder above it, or Poolhouse's state root, a folder above it or one inside it. Empty when
    nothing refuses it."""
    path = Path(real)
    if secretpaths.path_hit(real) is not None:
        return "credential location"
    if secretpaths.inside_home(path):
        return "home folder"
    if secretpaths.holds_home_dir(path):
        return "credential location"
    if _around(path, {home.home().resolve(), accountroots.account_roots()[0].resolve()}):
        return "state root"
    return ""


def project_refusal(real: str) -> str:
    """The key of the sentence (`refusals.SENTENCES`) that refuses the resolved folder ``real`` as a project to work in, or empty: what
    `never` refuses, a system folder, and a folder inside the working copy of another coding session."""
    why = never(real)
    if why:
        return {"credential location": "project_credential", "home folder": "project_home", "state root": "project_state"}[why]
    path = Path(real)
    if any(path == Path(each) or Path(each) in path.parents for each in SYSTEM):
        return "project_system"
    folders = [tempfile.gettempdir()]
    with contextlib.suppress(OSError):   # Windows: where the account has no LocalAppData, no working copy is made there either
        folders.append(str(source_snapshot.workspaces()))
    for stages in folders:
        held = Path(os.path.realpath(stages))
        if held in path.parents and path.relative_to(held).parts[0].startswith(STAGE_PREFIX):
            return "project_stage"
    return ""
