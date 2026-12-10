"""The sentinel's scan hashes a bounded share of the pinned files each round, the ones hashed longest ago first.

A scan that hashed every pinned file every twelfth round (and at every start) kept a daemon on a device with 500 GB of models at a full core for
ten minutes in each hour. Here the pins are real files, the store is the sentinel's own, and a change that keeps a file's size, mtime and inode
(which only a hash sees) tells which files a round hashed.
"""

from __future__ import annotations

import itertools
import os
import random
from pathlib import Path

import pytest

from poolhouse.sentinel import Sentinel, integrity, watch
from poolhouse.sentinel.policy import Mode

SIZE = 1 << 20


@pytest.fixture
def models(tmp_path):
    root = tmp_path / "models"
    root.mkdir()
    return root


@pytest.fixture
def node(tmp_path, models):
    ticks = itertools.count(1_000_000.0, 60.0)
    return Sentinel(tmp_path / "sentinel", roots=[models], clock=lambda: next(ticks))


def _pinned(node, models, names):
    paths = []
    for name in names:
        path = models / name
        path.write_bytes(random.Random(name).randbytes(SIZE))
        node.manifest.pin(path, "model", "test")
        paths.append(path)
    return paths


def _flip(path):
    """Change a byte and put back the size, mtime and inode a stat check compares."""
    saved = path.stat()
    data = bytearray(path.read_bytes())
    data[100] ^= 0xFF
    path.write_bytes(bytes(data))
    os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
    assert path.stat().st_ino == saved.st_ino


def _caught(found):
    return sorted(f.path for f in found if f.event.kind == "integrity.content_changed")


def test_a_round_hashes_only_its_share_and_the_next_round_the_files_verified_longest_ago(node, models):
    paths = _pinned(node, models, ["a.gguf", "b.gguf", "c.gguf"])
    for path in paths:
        _flip(path)
    assert node.scan() == []   # a plain scan hashes nothing whose stat is as pinned
    caught = []
    for _ in range(3):
        found = _caught(node.scan(hashing=SIZE))   # the share of one file
        assert len(found) == 1
        caught += found
    assert sorted(caught) == sorted(str(path) for path in paths)   # each file had its turn, none twice
    assert node.scan(hashing=SIZE) == []   # all three are held, and nothing is left to hash


def test_a_file_hashed_clean_waits_for_every_other_before_its_next_turn(node, models):
    paths = _pinned(node, models, ["a.gguf", "b.gguf", "c.gguf"])
    for _ in range(3):
        assert node.scan(hashing=SIZE) == []   # a, b and c are each hashed once, in some order
    for path in paths:
        _flip(path)
    caught = []
    for _ in range(3):
        found = _caught(node.scan(hashing=SIZE))
        assert len(found) == 1
        caught += found
    assert sorted(caught) == sorted(str(path) for path in paths)


def test_a_file_larger_than_the_share_is_still_hashed_one_per_round(node, models):
    (path,) = _pinned(node, models, ["big.gguf"])
    _flip(path)
    assert _caught(node.scan(hashing=1)) == [str(path)]


def test_the_periodic_scan_hashes_its_share_from_the_first_round_and_not_every_file(node, models):
    paths = _pinned(node, models, ["a.gguf", "b.gguf", "c.gguf"])
    for path in paths:
        _flip(path)
    scanner = watch.Scanner(node, 3600.0, hashing=SIZE)
    scanner._once()
    held = [path for path in paths if not path.exists()]   # a changed file is moved aside
    assert len(held) == 1, "the first round held every changed file: it hashed everything"
    scanner._once()
    assert len([path for path in paths if not path.exists()]) == 2


@pytest.mark.parametrize("kind, source, mode", [("model", "first-use", Mode.GUARDED), ("binary", "test", Mode.GUARDED),
                                                ("model", "test", Mode.OBSERVE)], ids=["first-use", "binary", "observe"])
def test_a_changed_file_that_is_never_held_does_not_keep_the_turn(node, models, kind, source, mode):
    node.mode = mode
    kept = models / "a-kept.gguf"
    kept.write_bytes(random.Random(kept.name).randbytes(SIZE))
    node.manifest.pin(kept, kind, source)
    (other,) = _pinned(node, models, ["b.gguf"])
    _flip(kept)
    _flip(other)
    caught = _caught(node.scan(hashing=SIZE)) + _caught(node.scan(hashing=SIZE))
    assert str(other) in caught, "the changed file that is never held kept the oldest turn"


@pytest.mark.parametrize("budget, rounds", [(SIZE, 2), (4 * SIZE, 1)], ids=["its-turn-passes", "same-round"])
def test_a_file_that_cannot_be_read_gives_up_its_turn_and_stops_no_other(node, models, monkeypatch, budget, rounds):
    unread, other = _pinned(node, models, ["a.gguf", "b.gguf"])
    real = integrity.sha256_file

    def refused(path, **kwargs):
        if Path(path) == unread:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, **kwargs)

    monkeypatch.setattr(integrity, "sha256_file", refused)
    _flip(other)
    with pytest.raises(PermissionError):   # the caller still hears of it
        node.scan(hashing=budget)
    for _ in range(rounds - 1):
        node.scan(hashing=budget)
    assert not other.exists(), "the changed file was never hashed"


def _written_while_hashed(monkeypatch, then):
    """Run ``then`` with another process writing each file just after its bytes were hashed: new bytes and a later mtime, no stat
    put back."""
    real = integrity.sha256_file

    def hash_then_write(path, **kwargs):
        digest, saved = real(path, **kwargs), Path(path).stat()
        Path(path).write_bytes(random.Random("later").randbytes(SIZE))
        os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns + 1_000_000_000))
        return digest

    with monkeypatch.context() as patch:
        patch.setattr(integrity, "sha256_file", hash_then_write)
        then()


@pytest.mark.parametrize("hashes", [
    lambda node, path: node.scan(hashing=SIZE),
    lambda node, path: node.verify_before_load(path),
    lambda node, path: node.changed_digest(node.manifest.pin_of(path)),
], ids=["scan", "load", "changed-digest"])
def test_a_file_written_after_it_was_hashed_is_hashed_again_before_a_load(node, models, monkeypatch, hashes):
    (path,) = _pinned(node, models, ["a.gguf"])
    _written_while_hashed(monkeypatch, lambda: hashes(node, path))
    assert not node.verify_before_load(path, cached=True), "the load took bytes nothing had hashed"


def test_a_round_keeps_for_a_file_only_the_stat_it_had_before_it_was_read(node, models, monkeypatch):
    (path,) = _pinned(node, models, ["a.gguf"])
    _written_while_hashed(monkeypatch, lambda: node.scan(hashing=SIZE))
    assert _caught(node.scan()) == [str(path)]   # its stat is not what was hashed, so a plain scan reads it


def test_a_round_that_finds_a_file_changed_takes_back_what_vouched_for_it(node, models):
    path = models / "own.gguf"
    path.write_bytes(random.Random(path.name).randbytes(SIZE))
    node.manifest.pin(path, "model", "first-use")
    assert node.verify_before_load(path)
    _flip(path)
    node.scan(hashing=SIZE)
    assert node.changed_digest(node.manifest.pin_of(path)), "the file the scan found changed still passes as verified"


def test_a_file_whose_stat_moved_is_hashed_once_and_not_every_round_until_its_turn(node, models):
    (path,) = _pinned(node, models, ["a.gguf"])
    saved = path.stat()
    os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns + 1_000_000_000))
    assert node.scan() == []
    assert node.manifest.pin_of(path).mtime_ns == path.stat().st_mtime_ns   # as pinned again: the next stat check passes
