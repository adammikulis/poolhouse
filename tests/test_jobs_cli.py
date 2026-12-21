"""``poolhouse job status``, ``wait KIND`` and ``stop KIND``: what this machine has recorded of its long commands, waiting on one, stopping
one -- against a real sleeping child, in the isolated state root, never ``~/.poolhouse``."""

from __future__ import annotations

import sys

import pytest

from poolhouse import jobs, procscan
from poolhouse.cli import main as poolhouse


def job(*words: str) -> int:
    return poolhouse(["job", *words])


def running(kind: str, *argv: str) -> tuple[jobs.Job, jobs.Run]:
    """A job of ``kind`` started under its watcher, as a long command is: a real child process of its own group."""
    made = jobs.save(jobs.Job(kind=kind, argv=(sys.executable, "-c", "import time; time.sleep(60)", *argv)))
    return made, jobs.run_detached(made)


def test_status_lists_what_is_recorded(tmp_path, capsys):
    assert job("status") == 0
    assert "is recorded" in capsys.readouterr().out

    made, run = running("ingest", "notes.pdf", "--out", "store")
    try:
        assert job("status", "ingest") == 0
        said = capsys.readouterr().out
        assert f"ingest {made.id}: running (pid {run.pid})" in said
        assert "notes.pdf --out store" in said and run.log in said
    finally:
        jobs.stop_run(run, grace_s=5)


def test_wait_blocks_on_the_named_kind_and_says_when_it_has_ended(capsys):
    assert job("wait", "bench") == 0
    assert "no bench job is running" in capsys.readouterr().out

    made = jobs.save(jobs.Job(kind="bench", argv=(sys.executable, "-c", "import time; time.sleep(0.3)")))
    run = jobs.run_detached(made)
    assert job("wait", "bench") == 0
    assert f"the bench job (pid {run.pid}) has ended" in capsys.readouterr().out
    assert jobs.standing(made) == "done"


def test_stop_ends_the_named_kind_and_its_whole_group(capsys):
    made, run = running("train")
    assert job("stop", "train") == 0
    assert f"stopped the train job (pid {run.pid})" in capsys.readouterr().out
    assert jobs.standing(made) == "stopped"
    assert not procscan.alive(run.pid, reap=True)
    assert job("stop", "train") == 1, "nothing of the kind is running now"
    assert "no train job is running" in capsys.readouterr().out


def test_wait_and_stop_need_a_name_and_a_status_of_nothing_known_is_refused(capsys):
    with pytest.raises(SystemExit):
        job("wait")
    with pytest.raises(SystemExit):
        job("stop")
    assert job("status", "nothing-of-the-kind") == 2
    assert "no agent or job nothing-of-the-kind" in capsys.readouterr().err
