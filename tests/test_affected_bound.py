"""An ordinary change never picks a near-full run, and what it picks covers it."""

import ast
from pathlib import Path

import affected
import pytest

ROOT = Path(__file__).resolve().parents[1]


def many(count: int) -> set[str]:
    return {f"tests/test_{number}.py" for number in range(count)}


def test_a_small_selection_is_run_whole():
    files = many(affected.LIMIT)
    assert affected.bounded(ROOT, affected.Selection(), files) == (sorted(files), "")


@pytest.mark.slow
@pytest.mark.timeout(900)   # a selection reads the whole tree
@pytest.mark.parametrize("changed", ["scripts/hooks/workspace_hook.py", "scripts/hooks/find_python.py", "scripts/sealed_git.py"])
def test_a_change_the_hooks_reach_keeps_their_tests_within_the_limit(changed):
    picked = affected.select(ROOT, [changed])
    kept = affected.runnable(ROOT, picked)
    assert len(kept) <= affected.LIMIT
    assert set(affected.HOOK_TESTS) <= set(kept)


def test_no_selection_outside_ci_runs_a_test_that_changes_the_device(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    files = many(3) | affected.REAL_DEVICE
    kept, note = affected.bounded(ROOT, affected.Selection(), files)
    assert kept == sorted(many(3)) and all(name in note for name in affected.REAL_DEVICE)
    monkeypatch.setenv("CI", "true")
    assert set(affected.bounded(ROOT, affected.Selection(), files)[0]) >= affected.REAL_DEVICE


def test_a_bounded_selection_names_what_it_leaves_out():
    files = many(affected.LIMIT + 1)
    kept, note = affected.bounded(ROOT, affected.Selection(), files)
    assert kept == [] and all(name in note for name in files)


def test_a_cut_selection_keeps_every_test_that_covers_a_changed_file(tmp_path, monkeypatch):
    monkeypatch.setattr(affected, "LIMIT", 2)
    (tmp_path / "src" / "poolhouse").mkdir(parents=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "poolhouse" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "poolhouse" / "store.py").write_text("ROOT = 1\n", encoding="utf-8")
    covering = {f"tests/test_{letter}.py" for letter in "abcz"}
    for rel in covering:
        (tmp_path / rel).write_text("from poolhouse import store\n", encoding="utf-8")
    (tmp_path / "tests" / "test_other.py").write_text("def test_it():\n    pass\n", encoding="utf-8")
    picked = affected.Selection(changed=["src/poolhouse/store.py"])
    kept, note = affected.bounded(tmp_path, picked, covering | {"tests/test_other.py"})
    assert kept == sorted(covering) and "tests/test_other.py" in note


def test_a_cut_selection_keeps_the_tests_that_check_a_changed_file_by_rule(tmp_path, monkeypatch):
    """A test a rule picks because it reads the changed file would fail on it, though it neither imports nor names it."""
    monkeypatch.setattr(affected, "LIMIT", 1)
    files = {"src/poolhouse/__init__.py": "",
             "src/poolhouse/store.py": "def add(parser):\n    parser.add_argument('--root')\n",
             "tests/test_a.py": "from poolhouse import store\n",
             "tests/test_commands.py": "PAGE = 'docs/commands.md'\n",
             "tests/test_documented_env_vars.py": "def test_it():\n    pass\n",
             "tests/test_loads.py": "import importlib\n\n\ndef test_it(name):\n    importlib.import_module(name)\n"}
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    picked = affected.select(tmp_path, ["src/poolhouse/store.py"])
    assert set(affected.runnable(tmp_path, picked)) == {rel for rel in files if rel.startswith("tests/")}


def importing(module: str) -> set[str]:
    """The test files with an import of ``poolhouse.<module>``, found without the selector."""
    out = set()
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module == f"poolhouse.{module}"
                                                     or (node.module == "poolhouse" and module in {a.name for a in node.names})):
                out.add(path.relative_to(ROOT).as_posix())
    return out


@pytest.mark.slow
@pytest.mark.timeout(900)   # a selection reads the whole tree
def test_the_change_that_went_red_runs_every_test_that_imports_the_keystore():
    """Pull request 563 reached 863 test files, and the cut at the limit, by name, lost `tests/test_real_machine.py`, which imports
    ``keystore``. These four of its changed modules are enough to pass the limit again."""
    changed = [f"src/poolhouse/{name}.py" for name in ("keystore", "home", "http", "serve/backend")]
    kept = set(affected.runnable(ROOT, affected.select(ROOT, changed)))
    importers = importing("keystore")
    assert len(kept) > affected.LIMIT and "tests/test_real_machine.py" in importers
    assert importers - affected.REAL_DEVICE <= kept
