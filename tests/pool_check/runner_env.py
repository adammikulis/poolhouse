"""The environment received tests run in, made on a device of a test rig from the libraries of the rig's own Python.

    python tests/pool_check/runner_env.py          makes it under this device's ``POOLHOUSE_HOME``

Plumbing: nothing is downloaded and no preflight runs. It is a virtual environment that reads the libraries of the Python running this, marked
as one that passed. The real one holds the whole ``test`` extra (over 6 GB on Linux), which no test and no CI job installs.
"""

from __future__ import annotations

import sys
import sysconfig
import venv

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


if __name__ == "__main__":
    build_here()
