"""The board package loads its names on first use, like poolhouse.serve: importing one submodule of it must not
load the rest of the package, and every name it exports and every submodule still resolves.

Each case runs a fresh interpreter with this checkout's src first on its path, so the result does not depend on what
an earlier test imported. The path is set in the code: `-I` ignores PYTHONPATH.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def run(code: str) -> str:
    """What ``code`` prints in a fresh isolated interpreter that imports this checkout."""
    done = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(SRC)!r}); {code}"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_importing_the_client_loads_neither_public_nor_autoapprove():
    """A hook command that needs only the client does not pay for the whole board package."""
    code = ("import poolhouse.board.client; "
            "print([n for n in ('public', 'autoapprove') if f'poolhouse.board.{n}' in sys.modules])")
    assert run(code) == "[]"


def test_every_name_of_the_package_resolves():
    """Each name of poolhouse.board.__all__ resolves to something."""
    code = "import poolhouse.board as b; print([n for n in b.__all__ if getattr(b, n) is None])"
    assert run(code) == "[]"


def test_poolhouse_board_stays_callable():
    """`import poolhouse` still gives a callable ph.board: ph.board(...) is connect, read through the module."""
    assert run("import poolhouse; print(callable(poolhouse.board))") == "True"


def test_a_submodule_is_still_an_attribute_of_the_package():
    """The commit hook, `scripts/lead-review` and runtime admission read `board.client` and `board.session` having
    imported only the package."""
    code = "from poolhouse import board; print([board.client.__name__, board.session.__name__])"
    assert run(code) == str(["poolhouse.board.client", "poolhouse.board.session"])


def test_a_name_the_package_lacks_is_still_missing():
    """Neither an export nor a submodule: an AttributeError, so `getattr` with a default and `hasattr` still work."""
    assert run("import poolhouse.board as b; print(hasattr(b, 'nothing_here'))") == "False"
