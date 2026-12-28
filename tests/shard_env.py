"""The environment received tests run in, already there in a test's own state. Plumbing: nothing is downloaded and no preflight runs, it is
a virtual environment that reads the libraries of the Python running the tests, marked as one that passed."""

from __future__ import annotations

import sys
import sysconfig
import venv

import pytest

from poolhouse.fleet import shard_runner


def build_here() -> None:
    """Make it, unless it is there."""
    if shard_runner.ready():
        return
    built = shard_runner.folder()
    venv.create(built, with_pip=False, symlinks=sys.platform != "win32")
    here = sysconfig.get_path("purelib")
    (shard_runner._site(built) / "here.pth").write_text(f"import site; site.addsitedir({here!r})\n")
    shard_runner._mark(built)


@pytest.fixture(autouse=True)
def runner_is_there():
    """Import this into a module whose tests run a shard."""
    build_here()
