"""A measurement in the background: detach, status, tail, stop, wait and resume.

Every fixture here is invented. Nothing reads a real store, a real graph, or a real server.
"""
from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import time

import pytest
from conftest import a_row

import poolhouse.bench as bench
from poolhouse import jobs
from poolhouse.bench import (
    Row,
    _named_in,
    _shown,
    history,
    progress as running,
    runs,
    save,
    underway as recording,
)
from poolhouse.bench.keep import _commit
from poolhouse.bench.progress import _status_line
from poolhouse.bench.run import _stop_on_sigterm
from poolhouse.bench.underway import measuring
from poolhouse.lock import only_one
from poolhouse.testing.fakes import FakeServe
from tests.kit.bench import (
    iris,
    offline_serving,
    preflight_ok,
)

pytestmark = pytest.mark.usefixtures("bench_context_named")


# -- the measuring subcommands detach themselves -------------------------------------------

def test_detach_runs_the_command_as_a_job_of_kind_bench_in_its_own_group_with_a_log_of_its_own(
        tmp_path, capsys, bench_files):
    """Not nohup, not &: a sweep started as a backgrounded shell command was killed the
    moment the agent that started it was resumed, and its log was a hand-made redirect
    into a scratch directory. A real run (`run tried --smoke` measures nothing but the
    plumbing), recorded in the one store."""


    argv = ["run", "tried", "--detach", "--no-prefetch", "--smoke"]
    assert bench.main(argv) == 0

    (job,) = jobs.of_kind("bench")
    command = list(job.argv)
    at = command.index("-m")        # the interpreter, whatever isolation flags jobs.py gives it
    assert command[0] == sys.executable and command[at:at + 2] == ["-m", "poolhouse.bench"]
    assert command[at + 2:] == [a for a in argv if a != "--detach"]
    assert "-u" in command[:at], "unbuffered, so the log is current while the run goes"
    run = jobs.latest(job)
    assert run is not None and run.process_group == run.pid, "a group of its own: a stop reaches it and what it started, nothing beside it"
    log = pathlib.Path(run.log)
    assert log.parent == tmp_path / "home" / "logs"
    assert log.name.startswith("run-tried-") and log.suffix == ".log"
    assert len(log.stem.split("-")[-1]) == 15                       # YYYYmmddTHHMMSS

    held = json.loads((tmp_path / "home" / "measuring.json").read_text())
    assert held["pid"] == run.pid and held["log"] == str(log)
    assert held["argv"] == [a for a in argv if a != "--detach"]
    assert held["started"]

    said = capsys.readouterr().out
    assert str(log) in said
    assert "python -m poolhouse.bench status" in said and "python -m poolhouse.bench tail -f" in said
    assert "python -m poolhouse.bench stop" in said

    assert jobs.wait_kind("bench", every=0.05) == 0
    assert jobs.standing(job) == "done", "the run it started really measured"
    assert "kept as bench:tried" in log.read_text()


def test_the_log_is_named_after_the_label_or_the_first_model():

    assert _named_in(["run", "with-shortlist", "--smoke"]) == "with-shortlist"
    assert _named_in(["concurrent", "e2b-4x3"]) == "e2b-4x3"
    assert _named_in(["sweep", "--serve", "/m/gemma-tiny.gguf", "--serve", "other"]) == "gemma-tiny"
    assert _named_in(["sweep", "--on", "e4b=http://127.0.0.1:8083"]) == "e4b"
    assert _named_in(["drafts", "hf:someone/tiny/tiny.gguf"]) == "tiny"
    assert _named_in(["sweep"]) == "bench", "nothing to name it after is still a name"


def _measuring(tmp_path, pid, *, log_lines=("first", "second", "third")):
    home = tmp_path / "home"
    (home / "logs").mkdir(parents=True, exist_ok=True)
    log = home / "logs" / "sweep-tiny-20260901T180000.log"
    log.write_text("\n".join(log_lines) + "\n")
    (home / "measuring.json").write_text(json.dumps(
        {"pid": pid, "argv": ["sweep", "--serve", "tiny"], "log": str(log),
         "started": "2026-09-01T18:00:00"}))
    return log


def test_status_says_what_is_measuring_or_that_nothing_is(tmp_path, capsys, bench_files):


    assert bench.main(["status"]) == 0
    assert capsys.readouterr().out.strip() == "nothing is measuring\nserving: nothing"

    _measuring(tmp_path, os.getpid())                     # alive: this very process
    assert bench.main(["status"]) == 0
    said = capsys.readouterr().out
    assert f"since 2026-09-01T18:00:00 (pid {os.getpid()})" in said
    assert "python -m poolhouse.bench sweep --serve tiny" in said
    assert "sweep-tiny-20260901T180000.log" in said
    assert "last: third" in said

    _measuring(tmp_path, 2 ** 22 + 12345)                # a pid nobody has
    assert bench.main(["status"]) == 0, "exit 0 either way"
    said = capsys.readouterr().out
    assert said.startswith("nothing is measuring; the last one")
    assert "has ended" in said and "last: third" in said


def test_tail_prints_the_end_of_the_log_and_follows_until_the_pid_is_gone(
        tmp_path, capsys, bench_files):

    assert bench.main(["tail"]) == 1
    assert "nothing has been detached" in capsys.readouterr().err

    _measuring(tmp_path, 2 ** 22 + 12345, log_lines=("one", "two", "three", "four"))
    assert bench.main(["tail", "-n", "2"]) == 0
    assert capsys.readouterr().out == "three\nfour\n"

    # -f on a measurement that has ended drains what is there and returns
    assert bench.main(["tail", "-n", "1", "-f"]) == 0
    assert capsys.readouterr().out == "four\n"

    # with no measuring.json at all, the latest log under logs/ is the one
    (tmp_path / "home" / "measuring.json").unlink()
    assert bench.main(["tail", "-n", "1"]) == 0
    assert capsys.readouterr().out == "four\n"


def test_stop_signals_the_measuring_pid_and_never_a_name(tmp_path, capsys, bench_files):


    assert bench.main(["stop"]) == 0
    assert capsys.readouterr().out.strip() == "nothing is measuring"

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _measuring(tmp_path, child.pid)
        assert bench.main(["stop"]) == 0
        said = capsys.readouterr().out
        assert said.startswith(f"stopped pid {child.pid}")
        assert child.wait(timeout=10) != 0, "it was signalled, not left to finish"
    finally:
        if child.poll() is None:
            child.kill()
    assert bench.main(["status"]) == 0
    assert capsys.readouterr().out.startswith("nothing is measuring")


def test_a_measuring_command_takes_sigterm_as_an_exit_so_its_server_comes_down(
        tmp_path, monkeypatch, bench_files, store):
    """`stop` sends SIGTERM. Left to the default, that kills the sweep between two lines
    and leaves the model it put up serving under nobody. As an exception, the `with
    serve(...)` runs its exit on the way out."""


    serving = FakeServe()

    def fake_measure(ask, questions, **kw):
        os.kill(os.getpid(), signal.SIGTERM)            # what `stop` does, from inside
        raise AssertionError("SIGTERM should have raised before this")

    monkeypatch.setattr(bench, "measure", fake_measure)
    offline_serving(monkeypatch, serving)
    preflight_ok(monkeypatch)
    graph = bench_files.graph()
    asked = bench_files.questions("who?")
    before = signal.getsignal(signal.SIGTERM)

    with pytest.raises(SystemExit) as left:
        bench.main(["sweep", "--serve", "tiny.gguf", "--plain-only", "--kept",
                    str(store), "--graph", str(graph),
                    "--questions", str(asked), "--store", "", "--serve-port", "1"])
    assert left.value.code == 128 + signal.SIGTERM
    assert [str(spec.model) for spec in serving.leased] == ["tiny.gguf"]
    assert len(serving.released) == 1, "the server was taken down on the way out"
    assert signal.getsignal(signal.SIGTERM) is before, "and the handler was put back"
    with only_one(tmp_path / "home" / "measuring.lock", wait=False):
        pass                                             # and the lock was let go


# -- a sweep resumes -------------------------------------------------------------------------

def test_a_resumed_sweep_measures_only_the_way_it_has_not_kept(
        monkeypatch, capsys, bench_files, store):
    """A sweep killed on its third model, re-run with --resume, costs the third model."""


    serving = FakeServe()

    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url})
    offline_serving(monkeypatch, serving)
    preflight_ok(monkeypatch)
    graph = bench_files.graph()
    asked = bench_files.questions()
    kept = store

    # two of three askings kept today at this context and slot count, one question each
    row = a_row("who works on compilers?", expected=["topic:compiler"], shown=["topic:compiler"])
    for label in ("tiny-plain", "tiny-plain-terse"):
        row.label = label
        save(kept, [row], server={"context": 32768, "slots": 1})
    # and a stale one for the third: a different question count, so it does not count
    row.label = "tiny-plain-card"
    save(kept, [row, a_row("and?", expected=[], shown=[])], server={"context": 32768, "slots": 1})
    # and a whole model kept, every way of it, which is then never loaded
    for label in ("other-plain", "other-plain-terse", "other-plain-card"):
        row.label = label
        save(kept, [row], server={"context": 32768, "slots": 1})

    argv = ["sweep", "--serve", "tiny.gguf", "--serve", "other.gguf", "--plain-only",
            "--also", "terse", "--also", "card", "--kept", str(kept), "--graph", str(graph),
            "--questions", str(asked), "--store", "", "--serve-port", "1", "--no-smoke"]
    assert bench._main([*argv, "--resume"]) == 0
    said = capsys.readouterr().out
    assert "skipping tiny-plain: kept at" in said
    assert "skipping tiny-plain-terse: kept at" in said
    assert "skipping other-plain: kept at" in said
    assert [str(spec.model) for spec in serving.leased] == ["tiny.gguf"], \
        "the model with a way still to measure, once"
    assert len(runs(kept, "tiny-plain-card")) == 2, "the third way was the only one measured"
    assert len(runs(kept, "tiny-plain")) == 1 and len(runs(kept, "other-plain")) == 1

    # --since after everything kept: nothing counts, and both models are served again
    serving.leased.clear()
    later = time.strftime("%FT%T", time.localtime(time.time() + 3600))
    assert bench._main([*argv, "--resume", "--since", later]) == 0
    assert [str(spec.model) for spec in serving.leased] == ["tiny.gguf", "other.gguf"]
    assert "skipping" not in capsys.readouterr().out

    # and a kept run at another context is another measurement, not this one
    monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url, "context": 8192,
                                                          "slots": 1})
    already = bench.resumable(kept, questions=1, context=32768, parallel=1)
    assert already("tiny-plain") is not None
    assert bench.resumable(kept, questions=1, context=8192, parallel=1)("tiny-plain") is None
    assert bench.resumable(kept, questions=1, context=65536, parallel=2)("tiny-plain") is None
    assert already("never-run") is None


def test_a_long_label_keeps_its_end_in_the_table():
    """The end of a label is the variant (`-terse`, `-card`); cutting it made three runs
    print as one. Mutation: cut from the end instead of the front."""

    assert _shown("gemma-4-E2B-it-plain-terse", 20).endswith("plain-terse")
    assert _shown("short") == "short"


def test_detach_writes_argv_started_and_commit_at_the_top_of_the_log(
        tmp_path, monkeypatch, capsys, bench_files):
    """The log's first lines are its record: `history` reads them back once
    `measuring.json` has moved on to the next run, and `measuring.json` carries the commit
    while the run is going (its own, written by the run itself). A real run each time."""


    monkeypatch.setattr(recording, "_commit", lambda root=None: "0f1e2d3 (dirty)")
    argv = ["run", "tried", "--detach", "--no-prefetch", "--smoke", "--also", "terse"]
    assert bench.main(argv) == 0
    capsys.readouterr()
    assert jobs.wait_kind("bench", every=0.05) == 0
    held = json.loads((tmp_path / "home" / "measuring.json").read_text())
    lines = pathlib.Path(held["log"]).read_text().splitlines()    # the run's own record took the lock after this: its commit is the real one
    assert lines[0].startswith("argv: ") and lines[0].endswith("-m poolhouse.bench run tried --no-prefetch --smoke --also terse")
    assert lines[1] == f"started: {held['started']}"
    assert lines[2] == "commit: 0f1e2d3 (dirty)"

    (tmp_path / "home" / "measuring.json").unlink()
    entry = history.history(tmp_path / "home", alive=lambda pid: False)[0]
    assert entry.commit == "0f1e2d3 (dirty)"
    assert entry.argv == [a for a in argv if a != "--detach"]
    assert entry.started == held["started"]

    # no repository to ask: the header has no commit line and the record an empty one
    monkeypatch.setattr(recording, "_commit", lambda root=None: "")
    assert bench.main(["run", "tried", "--detach", "--no-prefetch", "--smoke"]) == 0
    capsys.readouterr()
    assert jobs.wait_kind("bench", every=0.05) == 0
    held = json.loads((tmp_path / "home" / "measuring.json").read_text())
    lines = pathlib.Path(held["log"]).read_text().splitlines()
    assert lines[1] == f"started: {held['started']}" and not lines[2].startswith("commit:")


def test_detach_records_the_job_for_wait_and_status(capsys, bench_files):
    """`python -m poolhouse.bench wait` blocks on the jobs of kind bench in the one store,
    without refusing a second `--detach` -- the queue behind the lock is bench's own."""

    argv = ["run", "tried", "--detach", "--no-prefetch", "--smoke"]
    assert bench.main(argv) == 0
    assert bench.main(argv) == 0, "a second detach is not refused: bench queues it behind the measuring lock itself"
    capsys.readouterr()

    first, second = jobs.of_kind("bench")
    assert first.id != second.id and first.argv == second.argv
    assert jobs.latest(first).pid != jobs.latest(second).pid
    assert bench.main(["wait", "--every", "0.05"]) == 0
    assert "has ended" in capsys.readouterr().out
    assert [jobs.standing(first), jobs.standing(second)] == ["done", "done"]


def test_wait_blocks_on_the_running_job_and_says_when_it_has_ended(capsys, bench_files):


    assert bench.main(["wait"]) == 0
    assert "no bench job is running" in capsys.readouterr().out

    job = jobs.save(jobs.Job(kind="bench", argv=(sys.executable, "-c", "import time; time.sleep(0.3)")))
    run = jobs.run_detached(job)
    assert bench.main(["wait", "--every", "0.05"]) == 0
    assert f"the bench job (pid {run.pid}) has ended" in capsys.readouterr().out
    assert jobs.standing(job) == "done"


def test_commit_reads_the_short_sha_and_marks_a_dirty_tree(tmp_path):
    """Best effort against a repository made here: the sha, `(dirty)` once a file is left
    uncommitted, and "" where there is no repository at all."""


    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*words):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=quill",
                               "-c", "user.email=quill@invented.example", *words],
                              check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "first")
    sha = git("rev-parse", "--short", "HEAD")
    assert _commit(repo) == sha
    (repo / "note.txt").write_text("left over", encoding="utf-8")
    assert _commit(repo) == f"{sha} (dirty)"
    assert _commit(tmp_path / "nowhere") == ""


def test_a_sigterm_says_killed_before_it_raises(capsys):
    """`history` tells a stopped run from a crashed one by that word in its log."""


    with pytest.raises(SystemExit) as left:
        _stop_on_sigterm(signal.SIGTERM, None)
    assert left.value.code == 128 + signal.SIGTERM
    assert capsys.readouterr().out.startswith(history._KILLED)


def test_status_says_what_is_serving_and_what_the_job_kept(tmp_path, monkeypatch, capsys, store):
    """One command answers 'is anything benching, what is serving, what did it produce'
    -- Adam: 'you shouldn't have to write so much code to check bench status'."""

    row = iris("who welds?")
    bench.save(store, [row])
    # kept since a start before the save: the row is in the table; after it: nothing
    monkeypatch.undo()
    monkeypatch.setattr(running, "serving_lines", lambda: [])
    assert "tried" in running.results_since("2026-01-01T00:00:00", kept=store)
    assert running.results_since("2999-01-01T00:00:00", kept=store) == ""
    assert running.results_since("", kept=store) == ""

    monkeypatch.setattr(running, "measuring", lambda: None)
    monkeypatch.setattr(running, "measuring_file", lambda: tmp_path / "none.json")
    monkeypatch.setattr(running, "results_since",
                        lambda started, kept=None: "run  ctx  n\nwho-welds-row" if started else "")
    monkeypatch.setattr(running, "serving_lines",
                        lambda: ["  :8080  tiny.gguf  32k x2", "  :8082  small.gguf  128k x4"])
    said = running.status()
    assert said.startswith("nothing is measuring")
    assert ":8080  tiny.gguf  32k x2" in said and ":8082  small.gguf" in said
    assert "kept by it:" not in said, "no last job on record, so nothing was kept by one"
    (tmp_path / "none.json").write_text(json.dumps({"started": "2026-01-01T00:00:00", "log": "x"}))
    assert "kept by it:\nrun  ctx  n\nwho-welds-row" in running.status()
    monkeypatch.setattr(running, "serving_lines", lambda: [])
    assert "serving: nothing" in running.status()


def test_show_last_lists_only_the_newest_runs(capsys, store):

    for label in ("first", "second", "third"):
        bench.save(store, [Row(label=label, question="who welds?", expected=["person:iris"],
                               shown=["person:iris"], calls=3, answer_chars=200)])
    assert bench._main(["show", "--kept", str(store), "--last", "1"]) == 0
    said = capsys.readouterr().out
    assert "third" in said and "first" not in said and "second" not in said


def test_a_held_measuring_lock_with_no_record_still_reads_as_measuring(tmp_path, monkeypatch):
    """A machine whose GPU is busy must never read as idle. The lock names a live pid; the
    record beside it can be missing, and the answer is still "measuring"."""


    monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path))
    assert measuring() is None, "no lock, nothing measuring"

    (tmp_path / "measuring.lock").write_text(f"pid {os.getpid()}")
    held = measuring()
    assert held is not None and held["pid"] == os.getpid() and held["lock_only"]
    assert "measuring" in _status_line()
    assert "nothing is measuring" not in _status_line()

    (tmp_path / "measuring.lock").write_text("pid 2147483")   # nobody
    assert measuring() is None, "a lock whose holder has gone is not a measurement"


def test_a_record_beats_the_lock_it_was_written_beside(tmp_path, monkeypatch):
    """The record says what is being asked; the lock only says who. A live record wins, and
    an ended one does not resurrect itself through its own lock."""


    monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(tmp_path))
    (tmp_path / "measuring.lock").write_text(f"pid {os.getpid()}")
    (tmp_path / "measuring.json").write_text(json.dumps(
        {"pid": os.getpid(), "argv": ["sweep"], "log": "", "started": "", "how": {}}))
    assert measuring()["argv"] == ["sweep"]

    (tmp_path / "measuring.json").write_text(json.dumps(
        {"pid": os.getpid(), "argv": ["sweep"], "ended": True}))
    assert measuring() is None, "its own lock is not another measurement"


@pytest.mark.parametrize("module", ["run", "extract", "estimate"])
def test_a_bench_module_imports_first_in_a_fresh_interpreter(module):

    src = pathlib.Path(__file__).resolve().parent.parent / "src"
    done = subprocess.run([sys.executable, "-c", f"import poolhouse.bench.{module}"],
                          env={**os.environ, "PYTHONPATH": str(src)}, capture_output=True,
                          text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
