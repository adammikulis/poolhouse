"""The processes of a run on Linux are followed by the system's process table and ended with the stop-and-list walk macOS uses."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time

import pytest

from poolhouse.sandbox import process_tree
from tests.sandbox_kit import running



@pytest.fixture(autouse=True)
def linux():
    """These tests need the process table of Linux; macOS follows with kqueue (test_sandbox_process_tree)."""
    if not sys.platform.startswith("linux"):
        pytest.skip("the process table of Linux")


TREE = "import subprocess, sys; subprocess.Popen(['setsid', 'sleep', '60']); subprocess.Popen(['sleep', '60']); print('up', flush=True); sys.stdin.read()"


def start() -> tuple[subprocess.Popen, list[int]]:
    proc = subprocess.Popen([sys.executable, "-c", TREE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "up"
    return proc, [child.pid for child in process_tree.psutil.Process(proc.pid).children()]


def test_a_tree_ends_every_process_below_its_root_even_one_that_left_the_group():
    proc, children = start()
    try:
        tree = process_tree.follow(proc.pid)
        assert len(children) == 2 and all(child in tree for child in children) and tree.complete
        ended = process_tree.end(tree, stalled=5.0)
        assert ended.clean, ended
        assert not any(running(pid) for pid in children), "a process that called setsid is not in the group a group kill reaches"
        proc.wait(timeout=5)
    finally:
        proc.kill()
        proc.wait()
        process_tree.release(tree)


def test_a_tree_knows_when_each_of_its_processes_began_and_signals_none_that_began_otherwise():
    before = time.time()
    proc, children = start()
    after = time.time()
    try:
        tree = process_tree.follow(proc.pid)
        assert before - 0.05 <= tree.began(proc.pid) <= after + 0.05 and tree.began(1) is None
        stranger = subprocess.Popen(["sleep", "60"])
        try:
            lie = process_tree.Tree(stranger.pid)
            lie.begin(stranger.pid, time.time() - 3600)   # the pid is noted as another process's, so this one is not the tree's to end
            process_tree.end(lie, stalled=1.0)
            assert running(stranger.pid), "a process whose start is not the one noted is left alone"
        finally:
            stranger.kill()
            stranger.wait()
    finally:
        proc.kill()
        proc.wait()
        for child in children:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, 9)


def test_a_process_below_a_followed_one_is_a_member_and_one_beside_it_is_not():
    proc, children = start()
    other = subprocess.Popen(["sleep", "60"])
    try:
        tree = process_tree.follow(proc.pid)
        assert all(process_tree.member(tree, child) for child in children) and process_tree.member(tree, proc.pid)
        assert not process_tree.member(tree, other.pid)
    finally:
        other.kill()
        other.wait()
        proc.kill()
        proc.wait()
        for child in children:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child, 9)
