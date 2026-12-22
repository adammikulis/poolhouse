"""What the environment a command line sets means to the classifier: the variables that change how programs load code, and the folder
a command runs in. `poolhouse.shellprefix` reads them off the line; `findings` judges the variables, a `Trail` follows where the
line moves the shell and `inside` says whether a folder is the project's.

A folder is judged only where the line shows it. The shell keeps its folder from one call to the next and the classifier is not told
it, so a move from the folder the line started in, or to one a variable names, cannot be read and is not held against the line.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from poolhouse import home
from poolhouse.guard.harm import Finding
from poolhouse.guard.shellscan import has_expansion, has_glob

__all__ = ["Trail", "findings", "folder", "follow", "inside", "own_temporary", "parted"]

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


PWD = re.compile(r"^\$(?:PWD\b|\{PWD\})")
ADD_VALUES = frozenset({"-b", "-B", "--reason"})
"""The options of ``git worktree add`` that take a value."""


def folder(target: str, here: str) -> str:
    """The folder ``target`` names from ``here`` (``$PWD``), or "" when it cannot be read."""
    target = PWD.sub(".", target)
    if target == "-" or "$" in target or has_expansion(target) or has_glob(target):
        return ""
    path = home.expand(target)
    if not path.is_absolute():
        if not here:
            return ""
        path = Path(here) / path
    return os.path.normpath(path)


@dataclass(frozen=True)
class Trail:
    """Where a line has moved the shell: the ``folder`` it is in (None: where it started; "": it cannot be read), the ``previous``
    one (``cd -``), the ``held`` stack of ``pushd`` and the worktrees of the project the line ``added``."""

    folder: str | None = None
    previous: str | None = ""
    held: tuple[str | None, ...] = ()
    added: tuple[str, ...] = ()


def parted(trail: Trail, before: str, apart: list[Trail]) -> Trail:
    """``trail`` past the parentheses in ``before``: what a subshell moves ends with it, what it adds stays. ``apart`` is the stack of
    the shells left outside."""
    for mark in before:
        if mark == "(":
            apart.append(trail)
        elif mark == ")" and apart:
            trail = replace(apart.pop(), added=trail.added)
    return trail


def _added(argv: Sequence[str], here: str, roots: Sequence[str]) -> str:
    """The folder ``git worktree add`` in ``argv`` makes from the project, else "": not one that holds something already, which git
    refuses, and not a worktree of a repository the line shows to be another."""
    words = list(argv)
    if not words or Path(words[0]).name != "git":
        return ""
    words = words[1:]
    while words and words[0].startswith("-"):
        if words[0].startswith(("--git-dir", "--work-tree")):
            return ""
        if words[0] == "-C" and len(words) > 1:
            here = folder(words[1], here)
        words = words[2 if words[0] in ("-C", "-c") else 1:]
    if words[:2] != ["worktree", "add"] or (here and not inside(here, roots)):
        return ""
    words = words[2:]
    while words and words[0].startswith("-"):
        words = words[2 if words[0] in ADD_VALUES else 1:]
    made = folder(words[0], here) if words else ""
    try:
        return "" if made and any(Path(made).iterdir()) else made
    except FileNotFoundError:   # git makes it
        return made
    except (OSError, ValueError):   # a file, a folder that cannot be looked into or no path at all
        return ""


def follow(argv: Sequence[str], trail: Trail, roots: Sequence[str], alone: bool = False, maybe: bool = False) -> Trail:
    """``trail`` after the command ``argv``. ``alone``: it runs in a shell of its own (a pipe, ``&``), so it moves nothing; ``maybe``:
    it runs only if the command before failed (``||``), so where it leaves the shell cannot be read."""
    words = list(argv)
    while words[:1] in (["command"], ["builtin"]):
        words = words[1:]
    here = trail.folder or ""
    if made := _added(words, here, roots):
        trail = replace(trail, added=(*trail.added, made))
    name = words[0] if words else ""
    if alone or name not in ("cd", "pushd", "popd"):
        return trail
    target = next((word for word in words[1:] if word == "-" or not word.startswith(("-", "+"))), None)
    held = trail.held
    if name == "popd" or (name == "pushd" and target is None):   # `pushd` alone swaps with the top of the stack
        new, held = (held[-1], held[:-1]) if held else ("", held)
        held = (*held, trail.folder) if name == "pushd" else held
    else:
        held = (*held, trail.folder) if name == "pushd" else held
        new = trail.previous if target == "-" else folder(target or "~", here)
    return replace(trail, folder="" if maybe else new, previous=trail.folder, held=held)


def _shared(top: Path, claimed: bool = False) -> Path | None:
    """The git folder the checkout whose top is ``top`` shares with its other worktrees; None when ``top`` is no such top, or its
    ``.git`` file names a worktree that does not point back at it. A folder that is ``claimed`` to be the project's may not have a
    ``.git`` that is a link, which anyone can point at the project."""
    dot = top / ".git"
    if claimed and dot.is_symlink():
        return None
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


def inside(where: str, roots: Sequence[str], added: Sequence[str] = ()) -> bool:
    """Whether ``where`` is the project's: under a root or a worktree the line ``added``, or in a linked worktree (or the primary
    checkout) of a repository a root is a checkout of. Links are followed; "" and a path that cannot be looked at are not the
    project's, and without roots every folder is."""
    if not roots:
        return True
    if not where:
        return False
    try:
        here = Path(os.path.realpath(where))
        bases = [Path(os.path.realpath(home.expand(root))) for root in roots]
        if any(here == base or base in here.parents for base in [*bases, *(Path(os.path.realpath(one)) for one in added)]):
            return True
        top = next((at for at in (here, *here.parents) if (at / ".git").exists()), None)
        shared = _shared(top, claimed=True) if top else None
        return shared is not None and shared in [_shared(base) for base in bases]
    except (OSError, ValueError):
        return False


def _keeps(info: os.stat_result) -> bool:
    """Whether a folder with ``info`` keeps other accounts from replacing what this one has in it."""
    return info.st_uid in (0, os.getuid()) and not (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)


def own_temporary(where: str) -> bool:
    """Whether ``where`` is a temporary folder that this account alone writes, as a session's scratch folder and one ``mktemp`` makes
    are. One that is not there yet is judged by the folder it will be made in: in a sticky one (``/tmp``) it will be this account's.
    A path that cannot be looked at is none."""
    shared = () if os.name == "nt" else ("/tmp", "/var/tmp", "/var/folders")  # noqa: S108 - compared with, never written
    try:
        here = Path(os.path.realpath(where))
        named = [tempfile.gettempdir(), *shared]
        if not any(here == root or root in here.parents for root in (Path(os.path.realpath(one)) for one in named)):
            return False
        if os.name == "nt":   # the temporary folder is the user's own, and owners and modes say nothing there
            return True
        made = next(at for at in (here, *here.parents) if at.exists())
        info = made.stat()
        mine = info.st_uid == os.getuid() and not info.st_mode & 0o022
        return (mine or (made != here and bool(info.st_mode & stat.S_ISVTX))) and all(_keeps(above.stat()) for above in made.parents)
    except (OSError, ValueError):
        return False
