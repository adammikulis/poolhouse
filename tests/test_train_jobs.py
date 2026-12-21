"""A training run is hours, so it detaches and is a job of kind `train` in the one store, like every other long command.

Against real child processes in the isolated state root, never a real fine-tune and never a real ``~/.poolhouse``: what is under
test is the job, the run it keeps and the refusal, not the weights. A detached run that is given no data really starts and really
fails at once, which is how it is seen to be recorded.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from poolhouse import jobs, procscan
from poolhouse.train import run as train_run


def _sleeping(seconds: float = 60.0) -> tuple[jobs.Job, jobs.Run]:
    """A job of kind `train` running a real child that sleeps, under its watcher as a detached run is."""
    job = jobs.save(jobs.Job(kind="train", argv=(sys.executable, "-c", f"import time; time.sleep({seconds})")))
    return job, jobs.run_detached(job)


def _argv(tmp_path: Path) -> list[str]:
    return ["--recipe", "tool-calls", "--data", str(tmp_path / "data"),
            "--out", str(tmp_path / "out"), "--detach"]


def test_detach_records_the_run_as_a_job_of_kind_train(tmp_path, monkeypatch, capsys):
    """`detach` stores the job with its argv and starts its run, the log in the train home; `wait`, `stop` and `poolhouse job status` read it."""
    monkeypatch.setenv("POOLHOUSE_TRAIN_HOME", str(tmp_path / "home"))
    argv = _argv(tmp_path)
    assert train_run.main(argv) == 0
    (job,) = jobs.of_kind("train")
    command = list(job.argv)
    at = command.index("-m")
    assert command[at:at + 2] == ["-m", "poolhouse.train.run"], "the module, not a shell"
    assert command[at + 2:] == [a for a in argv if a != "--detach"], "the child does not detach again"
    run = jobs.latest(job)
    assert run is not None and run.process_group == run.pid
    log = Path(run.log)
    assert log.parent == tmp_path / "home" / "logs" and log.is_file()
    assert "argv:" in log.read_text(), "the log says what it is"
    assert "detached; the log is" in capsys.readouterr().out

    assert train_run.wait() == 0
    assert jobs.standing(job) == "failed", "no conversations under the data folder: the run really started and really ended"
    assert "no conversations" in log.read_text()


def test_a_second_detach_is_refused_while_one_is_still_training(tmp_path, monkeypatch, capsys):
    """Two fine-tunes on one machine share one GPU: both are slower and neither
    measurement is believable, so the second is refused rather than queued."""
    monkeypatch.setenv("POOLHOUSE_TRAIN_HOME", str(tmp_path / "home"))
    job, run = _sleeping()
    try:
        assert train_run.main(_argv(tmp_path)) == 2
        said = capsys.readouterr().err
        assert f"a training run (pid {run.pid}) is still going" in said
        assert "wait" in said and "stop" in said
        assert jobs.of_kind("train") == [job], "the refused run never made a job"
        assert train_run.running() == run.pid and train_run.current()["pid"] == run.pid
    finally:
        jobs.stop_run(run, grace_s=5)


def test_status_names_the_training_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("POOLHOUSE_TRAIN_HOME", str(tmp_path / "home"))
    assert train_run.main(["status"]) == 0
    assert "no job is recorded" in capsys.readouterr().out

    job, run = _sleeping()
    try:
        assert train_run.main(["status"]) == 0
        said = capsys.readouterr().out
        assert f"train {job.id}: running (pid {run.pid})" in said
        assert "time.sleep(60.0)" in said and run.log in said
    finally:
        jobs.stop_run(run, grace_s=5)


def test_wait_blocks_until_the_run_has_ended(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("POOLHOUSE_TRAIN_HOME", str(tmp_path / "home"))
    assert train_run.main(["wait"]) == 0
    assert "no train job is running" in capsys.readouterr().out

    job, run = _sleeping(2.0)
    done: list[int] = []
    thread = threading.Thread(target=lambda: done.append(train_run.wait(every=1.0)))
    thread.start()
    thread.join(timeout=30)
    assert done == [0] and not thread.is_alive()
    assert f"the train job (pid {run.pid}) has ended" in capsys.readouterr().out
    assert jobs.standing(job) == "done"


def test_stop_ends_the_run_and_its_group(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("POOLHOUSE_TRAIN_HOME", str(tmp_path / "home"))
    assert train_run.main(["stop"]) == 1
    assert "no train job is running" in capsys.readouterr().out

    job, run = _sleeping()
    assert train_run.main(["stop"]) == 0
    assert f"stopped the train job (pid {run.pid})" in capsys.readouterr().out
    assert jobs.standing(job) == "stopped" and not procscan.alive(run.pid, reap=True)
    assert train_run.running() == 0
