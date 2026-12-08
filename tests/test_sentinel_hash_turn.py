"""The sentinel's scan hashes a bounded share of the pinned files each round, the ones verified longest ago first.

A scan that hashed every pinned file every twelfth round (and at every start) kept a daemon on a device with 500 GB of models at a full core for
ten minutes in each hour. Here the pins are real files, the store is the sentinel's own, and a change that keeps a file's size, mtime and inode
(which only a hash sees) tells which files a round hashed.
"""

from __future__ import annotations

import itertools
import os
import random

import pytest

from poolhouse.sentinel import Sentinel, watch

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
