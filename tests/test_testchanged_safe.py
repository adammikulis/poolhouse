"""Changed-test selection must account for the complete diff."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import testchanged


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    root = tmp_path / 'repo'
    root.mkdir()
    git(root, 'init', '-q')
    git(root, 'config', 'user.name', 'Test agent')
    git(root, 'config', 'user.email', 'test@agents.invalid')
    (root / 'old').mkdir()
    (root / 'old' / 'source.py').write_text('old')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'base')
    git(root, 'branch', 'development')
    return root


def test_deleted_top_level_directory_is_selected(repo):
    git(repo, 'rm', '-qr', 'old')
    names, deleted, _ = testchanged.changes(repo, 'development')
    assert names == ['old/source.py']
    assert deleted == frozenset({'old/source.py'})


def test_explicit_invalid_base_fails(repo):
    with pytest.raises(RuntimeError):
        testchanged.changes(repo, 'missing-branch')


def test_unmapped_change_never_returns_partial_selection(repo, monkeypatch):
    choice = SimpleNamespace(files={'tests/test_one.py'}, unmapped={'unknown.data'},
                             reasons={'unknown.data': 'unknown'}, why={})
    monkeypatch.setattr(testchanged.affected, 'select', lambda *a, **k: choice)
    (repo / 'unknown.data').write_text('new')
    with pytest.raises(ValueError, match=r'unknown\.data'):
        testchanged.choice(repo, 'development')


def test_selection_keeps_loose_matches(repo, monkeypatch):
    choice = SimpleNamespace(files={'tests/test_one.py', 'tests/test_two.py'},
                             loose={'tests/test_two.py'}, unmapped=set(), why={})
    seen = []
    def select(*args, **kwargs):
        seen.append(kwargs)
        return choice
    monkeypatch.setattr(testchanged.affected, 'select', select)
    (repo / 'new.py').write_text('new')
    files, _ = testchanged.choice(repo, 'development')
    assert set(files) == choice.files
    assert seen[0]["use_memo"] is False


def test_filenames_with_newlines_are_not_split(repo):
    name = "odd\nname.py"
    (repo / name).write_text("new")
    names, _, _ = testchanged.changes(repo, 'development')
    assert names == [name]


def test_staged_change_is_selected_even_when_worktree_matches_base(repo):
    path = repo / 'old' / 'source.py'
    path.write_text('staged')
    git(repo, 'add', 'old/source.py')
    path.write_text('old')
    names, gone, _ = testchanged.changes(repo, 'development')
    assert names == ['old/source.py']
    assert not gone


def test_transitive_importers_are_selected(repo):
    files = {
        'src/poolhouse/__init__.py': '',
        'src/poolhouse/c.py': 'VALUE = 1\n',
        'src/poolhouse/b.py': 'from poolhouse.c import VALUE\n',
        'tests/test_example.py': 'from poolhouse.b import VALUE\n',
    }
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, 'add', 'src', 'tests')
    git(repo, 'commit', '-qm', 'add modules')
    git(repo, 'branch', '-f', 'development')
    (repo / 'src/poolhouse/c.py').write_text('VALUE = 2\n')
    selected, _ = testchanged.choice(repo, 'development')
    assert 'tests/test_example.py' in selected


def test_transitive_importers_of_changed_script_are_selected(repo):
    files = {
        'scripts/tool.py': 'print(1)\n',
        'src/poolhouse/__init__.py': '',
        'src/poolhouse/c.py': 'SCRIPT = "scripts/tool.py"\n',
        'src/poolhouse/b.py': 'from poolhouse.c import SCRIPT\n',
        'tests/test_example.py': 'from poolhouse.b import SCRIPT\n',
    }
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, 'add', 'scripts', 'src', 'tests')
    git(repo, 'commit', '-qm', 'add script and users')
    git(repo, 'branch', '-f', 'development')
    (repo / 'scripts/tool.py').write_text('print(2)\n')
    selected, _ = testchanged.choice(repo, 'development')
    assert 'tests/test_example.py' in selected
