"""Changed-test selection must account for the complete diff."""
import subprocess
import sys
from pathlib import Path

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








def test_dynamic_production_import_requires_full_tier(repo):
    path = repo / 'src/poolhouse/dispatch.py'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('import importlib\nimportlib.import_module(f"poolhouse.{name}")\n')
    git(repo, 'add', 'src')
    git(repo, 'commit', '-qm', 'add dynamic dispatch')
    git(repo, 'branch', '-f', 'development')
    path.write_text(path.read_text() + '# changed\n')
    files, _ = testchanged.choice(repo, 'development')
    assert files is None
