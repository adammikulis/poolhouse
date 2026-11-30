"""The report a person reads their overhead from: `scripts/teststore_report.py` over a store of its own.

The figures in docs/test-execution.md's fixed-overhead note are what this script prints from the
runner's job store. These tests build a small store - records in the store's own shape, `spec.json`
and `status.json` a job each - and pin what the script says about them: the runs it counts, the
runs it keeps out, and the medians it prints. A store this machine has grown is too heavy to pin
against; the shape it holds is not.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "scripts")]

import teststore_report as report  # noqa: E402


def job(  # noqa: PLR0913
    scope: Path,
    name: str,
    argv: list[str],
    *,
    started: float,
    wall: float,
    state="done",
    exit_code=0,
    fixed=4.2,
    queued=0.0,
    ran=1,
):
    """One job record, in the store's shape: `spec.json` says what ran, `status.json` says what it cost."""
    place = scope / "jobs" / name
    place.mkdir(parents=True)
    (place / "spec.json").write_text(json.dumps({"argv": argv}), encoding="utf-8")
    (place / "status.json").write_text(
        json.dumps({"state": state, "exit": exit_code, "started": started, "finished": started + wall,
                    "fixed_s": fixed, "queued_s": queued, "summary": {"ran": ran}}),
        encoding="utf-8")


def day(hour: float = 12.0, *, iso: str) -> float:
    """A timestamp on the given ISO day, at a fixed hour: the record's own `started` says its date.

    The only spelling is `day(iso=...)`: the day must be named, so a call that leaves it out cannot
    stand. `scripts/teststore_report.py` reads a record's day from its `started` seconds directly.
    """
    return datetime.fromisoformat(f"{iso}T{int(hour):02d}:00:00").timestamp()


def store(tmp_path):
    """A store of the shape the overhead note reads, across two days."""
    before, after = "2026-11-27", "2026-11-28"
    # two passed one-file runs that started pytest: 10 s and 20 s wall, 4 s fixed each
    job(tmp_path, "a1", ["all", "tests/test_one.py", "-n", "1"], started=day(iso=before), wall=10.0)
    job(tmp_path, "a2", ["all", "tests/test_one.py", "-n", "0"], started=day(iso=before), wall=20.0, fixed=5.0)
    # a one-file run served from a stored pass starts no pytest
    job(tmp_path, "a3", ["all", "tests/test_one.py", "-n", "1"], started=day(iso=before), wall=2.0, ran=0)
    # what a report must keep out of the one-file count, each for its own reason
    job(tmp_path, "x1", ["fast", "tests/test_one.py", "-n", "1"], started=day(iso=before), wall=9.0)   # another tier
    job(tmp_path, "x2", ["all", "tests/test_one.py", "tests/test_two.py", "-n", "1"], started=day(iso=before), wall=30.0)   # two files
    job(tmp_path, "x3", ["all", "tests/test_one.py", "-n", "4"], started=day(iso=before), wall=8.0)    # not sequential
    def status(state="done", exit_code=0, ran=1):
        if state != "done":
            return state
        return "failed" if exit_code else "done"    # a run the runner marks failed is not `done`

    job(tmp_path, "x4", ["all", "tests/test_one.py", "-n", "1"], started=day(iso=before), wall=9.0,
        exit_code=1)    # a run that did not pass: `done` with a failing exit, which the pass rule keeps out
    job(tmp_path, "x5", ["all", "tests/test_one.py", "-n", "1"], started=day(iso=after), wall=6.0)     # outside the window
    (tmp_path / "jobs" / "x6").mkdir()    # a half-written job describes no run
    return before


def test_the_store_keeps_the_one_file_sequential_passes(tmp_path):
    since = store(tmp_path)
    rows = report.records(tmp_path, since, since)
    assert len(rows) == 7, [row["id"] for row in rows]    # every finished record of the two days: x6 was half-written, and x5 lies past both
    kept = {row["id"] for row in report.one_file(rows, 10.9)}
    assert kept == {"a1", "a2", "a3", "x4"}, kept
    assert [row["exit"] for row in report.one_file(rows, 10.9) if row["id"] == "x4"] == [1]    # the failing exit rides into the pass rule


def test_the_report_counts_a_passing_one_file_run_by_its_own_record(tmp_path, capsys):
    since = store(tmp_path)
    rows = [r for r in report.one_file(report.records(tmp_path, since, since), 10.9)
            if not r["ran"] or r["exit"] == 0]
    report.say(rows, "one-file passed runs that started pytest", 10.9)
    said = capsys.readouterr().out
    assert "3 records" in said
    assert "wall median 10.0 s, range 2.0 to 20.0 s" in said    # (10 + 20) / 2 over a3, a1, a2
    assert "fixed median 4.2 s" in said    # a3 carries the same fixed record as a1
    assert "queue median 0.0 s" in said
    assert "1 served from stored passes" in said    # a3 started none


def test_the_quiet_rows_are_told_apart_from_the_busy_ones(tmp_path, capsys):
    since = store(tmp_path)
    rows = report.one_file(report.records(tmp_path, since, since), 10.9)
    rows = [r for r in rows if not r["ran"] or r["exit"] == 0]
    report.say(rows, "one-file runs", 10.9)
    said = capsys.readouterr().out
    # a1 (10 s) and a3 (2 s) stand at or under the quiet limit; a2 (20 s) is the machine being busy
    assert "the 2 quiet records" in said
    assert "fixed median 4.2 s" in said


def test_a_run_the_store_cannot_time_is_counted_without_phases(tmp_path, capsys):
    """A run the store timed but recorded no phases of is counted in its wall, and asks no phase median.

    The runner records `fixed_s` only when pytest reported its phases; a record without them is a
    real run a person still reads their wall from.
    """
    store(tmp_path)
    only = tmp_path / "one"    # a store of the one record this test is about, not the whole fixture
    job(only, "u1", ["all", "tests/test_one.py", "-n", "1"], started=day(iso="2026-11-27"),
        wall=15.0, fixed=None, queued=None)
    rows = [r for r in report.one_file(report.records(only, "2026-11-27", "2026-11-27"), 10.9)
            if not r["ran"] or r["exit"] == 0]
    report.say(rows, "one-file runs", 10.9)
    said = capsys.readouterr().out
    assert "1 records" in said and "wall median 15.0 s" in said
    assert "fixed median" not in said    # no phases to take the median of, so none is printed
