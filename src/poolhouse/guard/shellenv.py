"""What the environment a command line sets means to the classifier: the variables that change how programs load code, and the folder
a command runs in. `poolhouse.shellprefix` reads them off the line; `findings` judges the variables, `moved` follows ``cd`` and
`inside` says whether a folder is the project's.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from poolhouse import home
from poolhouse.guard.harm import Finding
from poolhouse.guard.shellscan import has_expansion, has_glob

__all__ = ["findings", "folder", "inside", "moved"]

LOADER_VARS = frozenset({
    "PATH", "BASH_ENV", "ENV", "IFS", "CDPATH", "PROMPT_COMMAND", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "NODE_OPTIONS",
    "NODE_PATH", "PERL5OPT", "PERL5LIB", "RUBYOPT", "RUBYLIB", "RUSTC_WRAPPER", "EDITOR", "VISUAL", "PAGER", "SHELL", "SSH_ASKPASS",
    "SUDO_ASKPASS", "BROWSER"})
LOADER_PREFIXES = ("LD_", "DYLD_", "BASH_FUNC_", "GIT_SSH", "GIT_EXTERNAL_DIFF", "GIT_PAGER", "GIT_EDITOR", "GIT_ASKPASS",
                   "GIT_PROXY_COMMAND", "GIT_CONFIG", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR", "PIP_", "NPM_CONFIG_", "npm_config_")
NAMES_A_PROGRAM = frozenset({"EDITOR", "VISUAL", "PAGER", "GIT_PAGER", "GIT_EDITOR"})
INERT = frozenset({"", "cat", "true", ":"})
"""The values of a variable in `NAMES_A_PROGRAM` that start nothing new (``PAGER=cat``)."""


def findings(variables: Sequence[tuple[str, str]]) -> list[Finding]:
    """What setting ``variables`` (each a name and its value) means."""
    found = []
    for name, value in variables:
        if has_expansion(name) or has_glob(name):
            found.append(Finding("unsure", "sets a variable whose name cannot be read, so it may change how programs load code"))
        elif name == "POOLHOUSE_TESTS":
            found.append(Finding("unsure", "names the command that `poolhouse test` hands its run to"))
        elif (name in LOADER_VARS or name.startswith(LOADER_PREFIXES)) and not (name in NAMES_A_PROGRAM and value in INERT):
            found.append(Finding("unsure", "sets a variable that changes how programs load code"))
    return found


def folder(target: str, here: str) -> str:
    """The folder ``target`` names from ``here``, or "" when it cannot be read."""
    if target == "-" or has_expansion(target) or has_glob(target):
        return ""
    path = home.expand(target)
    if not path.is_absolute():
        if not here:
            return ""
        path = Path(here) / path
    return os.path.normpath(path)


def moved(argv: Sequence[str], here: str, held: list[str]) -> str | None:
    """The folder ``cd``, ``pushd`` or ``popd`` leaves the shell in from ``here`` ("" when it cannot be read), or None when ``argv``
    moves nothing. ``held`` is the stack of ``pushd``."""
    words = list(argv)
    while words[:1] in (["command"], ["builtin"]):
        words = words[1:]
    if words[:1] == ["popd"]:
        return held.pop() if held else ""
    if words[:1] not in (["cd"], ["pushd"]):
        return None
    if words[0] == "pushd":
        held.append(here)
    return folder(next((word for word in words[1:] if word == "-" or not word.startswith("-")), "~"), here)


def _shared(top: Path) -> Path | None:
    """The git folder the checkout whose top is ``top`` shares with its other worktrees; None when ``top`` is no such top, or its
    ``.git`` file names a worktree that does not point back at it."""
    dot = top / ".git"
    if dot.is_dir():
        return Path(os.path.realpath(dot))
    if not dot.is_file():
        return None
    try:
        with dot.open(encoding="utf-8") as stream:
            kind, _, named = stream.read(4096).strip().partition(": ")
        private = Path(os.path.realpath(top / named))
        with (private / "gitdir").open(encoding="utf-8") as stream:
            back = stream.read(4096).strip()
    except (OSError, ValueError):
        return None
    if kind != "gitdir" or private.parent.name != "worktrees" or os.path.realpath(private / back) != os.path.realpath(dot):
        return None
    return private.parent.parent


def inside(where: str, roots: Sequence[str]) -> bool:
    """Whether ``where`` is the project's: under a root, or in a linked worktree (or the primary checkout) of a repository a root is a
    checkout of. Links are followed; a folder that could not be read ("") is not the project's, and without roots every folder is."""
    if not roots:
        return True
    if not where:
        return False
    here = Path(os.path.realpath(where))
    bases = [Path(os.path.realpath(home.expand(root))) for root in roots]
    if any(here == base or base in here.parents for base in bases):
        return True
    top = next((at for at in (here, *here.parents) if (at / ".git").exists()), None)
    shared = _shared(top) if top else None
    return shared is not None and shared in [_shared(base) for base in bases]
