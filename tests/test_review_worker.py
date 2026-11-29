"""Review-worker plumbing; no model is simulated."""

import pytest

from poolhouse import review_worker
from poolhouse.net import git


def test_review_worker_refuses_a_different_commit_before_model_admission(tmp_path):
    git.run(['init', '-b', 'development', str(tmp_path)])
    git.run(['-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
             'commit', '--allow-empty', '-m', 'fixture'], cwd=tmp_path)
    with pytest.raises(ValueError, match='commit'):
        review_worker.source(tmp_path, 'a' * 40)


def test_review_worker_reads_the_commit_only_while_checkout_is_clean(tmp_path):
    git.run(['init', '-b', 'development', str(tmp_path)])
    git.run(['-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
             'commit', '--allow-empty', '-m', 'fixture'], cwd=tmp_path)
    commit = git.run(['rev-parse', 'HEAD'], cwd=tmp_path).stdout.strip()
    assert 'fixture' in review_worker.source(tmp_path, commit)
    (tmp_path / 'pending').write_text('uncommitted')
    with pytest.raises(ValueError, match='clean'):
        review_worker.source(tmp_path, commit)
