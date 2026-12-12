"""``poolhouse job status``, ``wait KIND`` and ``stop KIND``: what this machine has recorded of its long commands, waiting on one, stopping
one -- against a real sleeping child, in the isolated state root, never ``~/.poolhouse``."""

from __future__ import annotations

import subprocess
import sys

import pytest

from poolhouse import jobs
from poolhouse.cli import main as poolhouse


def job(*words: str) -> int:
    return poolhouse(["job", *words])


def test_status_lists_what_is_recorded(tmp_path, capsys):
    assert job("status") == 0
    assert "is recorded" in capsys.readouterr().out

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        jobs.record("ingest", pid=child.pid, argv=["notes.pdf", "--out", "store"], log="ingest.log")
        assert job("status") == 0
        said = capsys.readouterr().out
        assert f"ingest: running (pid {child.pid})" in said
        assert "notes.pdf --out store" in said and "ingest.log" in said
    finally:
        child.kill()
        child.wait(timeout=10)


def test_wait_blocks_on_the_named_kind_and_says_when_it_has_ended(capsys):
    assert job("wait", "bench") == 0
    assert "no bench job is running" in capsys.readouterr().out

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
    jobs.record("bench", pid=child.pid, argv=["sweep"], log="b.log")
    assert job("wait", "bench") == 0
    assert f"the bench job (pid {child.pid}) has ended" in capsys.readouterr().out
    assert child.wait(timeout=10) == 0


def test_stop_ends_the_named_kind_and_clears_its_record(capsys):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    jobs.record("train", pid=child.pid, argv=["run"], log="t.log")
    try:
        assert job("stop", "train") == 0
        child.wait(timeout=10)
        assert f"stopped the train job (pid {child.pid})" in capsys.readouterr().out
        assert not (jobs.home_dir() / "train.json").exists()
    finally:
        if child.poll() is None:                # pragma: no cover - only on a hung child
            child.kill()


def test_wait_and_stop_need_a_name_and_a_status_of_nothing_known_is_refused(capsys):
    with pytest.raises(SystemExit):
        job("wait")
    with pytest.raises(SystemExit):
        job("stop")
    assert job("status", "nothing-of-the-kind") == 2
    assert "no agent or job nothing-of-the-kind" in capsys.readouterr().err
