"""How the guards look at a path that a command line names: a path that cannot be looked at (a folder that cannot be entered, a name
too long, a NUL byte, half a character) is answered, never raised. A hook allows a call it failed to judge, so one such word would
let every command after it on the line pass.

Ask here, or `os.path.lexists`, and not the `pathlib.Path` methods of these names, which raise before Python 3.14. Standard library
only: the hooks load `worktreerules` and `protectedwrites` by path, and these load this file the same way."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

__all__ = ["exists", "is_dir", "is_file", "is_link", "real"]


def _asked(question: Callable[[], bool]) -> bool:
    try:
        return question()
    except (OSError, ValueError):
        return False


def exists(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` leads to something that can be looked at."""
    return _asked(Path(path).exists)


def is_dir(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` can be seen to be a folder."""
    return _asked(Path(path).is_dir)


def is_file(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` can be seen to be a plain file."""
    return _asked(Path(path).is_file)


def is_link(path: str | os.PathLike[str]) -> bool:
    """Whether ``path`` can be seen to be a link."""
    return _asked(Path(path).is_symlink)


def real(path: str | os.PathLike[str]) -> str:
    """``path`` with its links followed; where that cannot be done, ``path`` as written, made absolute."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return os.path.normpath(Path(path).absolute())
