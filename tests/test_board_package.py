"""The board package loads its names on first use, like poolhouse.serve: importing one submodule of it must not
load the rest of the package, every name it exports still resolves, and a module that reads a submodule imports it
itself.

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


def test_a_module_that_reads_a_submodule_imports_it():
    """`board.client` and `board.session` are attributes only once something imports them, so each module that reads
    one imports it itself and works as the first import of a process."""
    for module in ("poolhouse.runtime_unmerged", "poolhouse.workspace.release_check"):
        code = f"import {module} as m; print(callable(m.board_client.Client), callable(m.board_session.Session))"
        assert run(code) == ' '.join(['True'] * 2), module


def test_the_client_loads_the_launcher_only_to_start_a_node():
    """The launcher brings the updater, and it reaches back into the client: a client that autostarts nothing loads
    neither."""
    code = ("import poolhouse.board.client; "
            "print([n for n in ('node_launch', 'runtime_unmerged') if f'poolhouse.{n}' in sys.modules])")
    assert run(code) == "[]"
