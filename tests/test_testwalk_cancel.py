"""Test preflight file work stops at safe cancellation boundaries."""

import ctypes
from pathlib import Path
from types import SimpleNamespace

import affected
import pytest
import testnode
import testreuse_key
import testslots


def test_hash_checks_cancellation_during_large_files(tmp_path):
    path = tmp_path / 'source'
    path.write_bytes(b'x' * (3 * 1024 * 1024))
    checks = []

    def cancel():
        checks.append(True)
        if len(checks) == 2:
            raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            testnode.digest(path)
    finally:
        testslots.CHECK_CANCELLED.reset(token)


def test_cancelled_stage_keeps_the_previous_file(tmp_path):
    app, work = tmp_path / 'app', tmp_path / 'work'
    app.mkdir()
    work.mkdir()
    (app / 'source').write_bytes(b'x' * (3 * 1024 * 1024))
    target = work / 'source'
    target.write_text('previous')

    def cancel():
        if any(path.stat().st_size for path in work.glob('*.tmp')):
            raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            testnode.stage(app, ['source'], work)
    finally:
        testslots.CHECK_CANCELLED.reset(token)
    assert target.read_text() == 'previous'
    assert sorted(path.name for path in work.iterdir()) == ['source']


def test_snapshot_checks_cancellation_while_walking(tmp_path):
    for n in range(3):
        (tmp_path / str(n)).write_text('x')
    checks = []

    def cancel():
        checks.append(True)
        if len(checks) == 2:
            raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            testreuse_key.snapshot(tmp_path)
    finally:
        testslots.CHECK_CANCELLED.reset(token)


def test_change_selection_checks_cancellation_while_indexing(tmp_path):
    source = tmp_path / 'src' / 'poolhouse'
    source.mkdir(parents=True)
    for n in range(3):
        (source / f'{n}.py').write_text('x = 1')
    checks = []

    def cancel():
        checks.append(True)
        if len(checks) == 2:
            raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            affected.index(tmp_path)
    finally:
        testslots.CHECK_CANCELLED.reset(token)


def test_cancel_after_clone_does_not_publish_or_leave_staging(tmp_path, monkeypatch):
    seed, own = tmp_path / 'seed', tmp_path / 'own'
    source, target = seed / 'target', own / 'target'
    source.mkdir(parents=True)
    (source / 'item').write_text('item')
    monkeypatch.setenv(testnode.SEED_ENV, str(seed))
    monkeypatch.setenv(testnode.CARGO_ENV, str(own))
    monkeypatch.setattr(testnode.sys, 'platform', 'darwin')
    cloned = []

    def clone(_source, destination, _flags):
        Path(destination.decode()).mkdir()
        cloned.append(True)
        return 0

    monkeypatch.setattr(ctypes, 'CDLL', lambda *_args, **_kwargs: SimpleNamespace(clonefile=clone))

    def cancel():
        if cloned:
            raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            testnode.seeded(target)
    finally:
        testslots.CHECK_CANCELLED.reset(token)
    assert not target.exists()
    assert not list(own.glob('.target.seed-*'))
