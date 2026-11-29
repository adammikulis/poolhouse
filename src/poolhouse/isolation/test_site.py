"""What every Python of a fenced test run does as it starts: it is installed as the run's ``sitecustomize`` (`isolation.test_fence`).

A fenced run writes no name in the shared temporary folder but one carrying the run's tag, so that it can change nothing another process keeps
there, a script a shell is about to read among it. Tests and the product make short folders there by name (a Unix socket's path has a small
limit): each such name is given the tag after its prefix, which keeps the prefix others look for. Elsewhere, and with no tag set, nothing
changes. Standard library only.
"""

from __future__ import annotations

import functools
import os
import tempfile

TAG_ENV = "POOLHOUSE_TEST_TMP_TAG"
"""Names the tag of this fenced run."""
SHARED = ("/tmp", "/private/tmp")  # noqa: S108 - the folder whose names are tagged


def tagging(tag: str) -> None:
    """Have `tempfile` give the names it makes in the shared temporary folder ``tag``: `mkdtemp`, `mkstemp` and what is built on them, and
    `NamedTemporaryFile` where the folder is named."""
    def folder_of(value: object) -> str:
        return os.path.normpath(os.fsdecode(value)) if isinstance(value, str | os.PathLike) else ""

    def made(make):
        @functools.wraps(make)
        def one(suffix=None, prefix=None, dir=None, *rest, **named):
            if folder_of(dir) in SHARED and not isinstance(prefix, bytes):
                prefix = f"{tempfile.gettempprefix() if prefix is None else prefix}{tag}"
            return make(suffix, prefix, dir, *rest, **named)

        return one

    tempfile.mkdtemp, tempfile.mkstemp = made(tempfile.mkdtemp), made(tempfile.mkstemp)
    named_file = tempfile.NamedTemporaryFile

    @functools.wraps(named_file)
    def named_temporary(*arguments, **named):
        if folder_of(named.get("dir")) in SHARED:
            named["prefix"] = f"{named.get('prefix') or tempfile.gettempprefix()}{tag}"
        return named_file(*arguments, **named)

    tempfile.NamedTemporaryFile = named_temporary


if os.environ.get(TAG_ENV, "").isalnum():
    tagging(os.environ[TAG_ENV])
