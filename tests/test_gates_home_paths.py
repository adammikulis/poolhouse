"""What home-paths counts: a home directory resolved in place, or the state root as a literal."""

from __future__ import annotations

from pathlib import Path

import pytest
from gates import home_paths

from tests.kit.found_helpers import found

REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("line", [
    'ROOT = "~/.poolhouse/traind"',
    'def f(root="~/.poolhouse/bench"):\n    return root',
    'where = Path.cwd() / ".poolhouse"',
    'ap.add_argument("--root", default="~/.poolhouse")',
])
def test_a_literal_state_path_is_found(tmp_path, line: str) -> None:
    assert found(tmp_path, line + "\n", home_paths.find)


@pytest.mark.parametrize("line", [
    'HELP = "the key file (default: ~/.poolhouse/pool.key)"',
    'def f():\n    """Kept under ``~/.poolhouse/bench``."""',
    'ROOT = state("traind")',
])
def test_prose_naming_the_path_is_left_alone(tmp_path, line: str) -> None:
    assert not found(tmp_path, line + "\n", home_paths.find)


def test_the_module_that_resolves_paths_may_name_them(tmp_path) -> None:
    assert not found(tmp_path, 'ROOT = ".poolhouse"\n', home_paths.find, name="home.py")


def test_the_library_holds_none() -> None:
    assert [(f.path, f.line, f.detail) for f in home_paths.find(REPO)] == []
