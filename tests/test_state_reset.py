"""The install-time reset of the one-job rename: the old state goes once, at the first start of the new build, and a running job makes it wait.

Everything runs against a temporary state root; the account's own state is never named.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from poolhouse import jobs, state_reset

REPO = Path(__file__).resolve().parent.parent


def old_state(root: Path) -> None:
    for name in state_reset.CLEARED:
        (root / name / "inner").mkdir(parents=True)
        (root / name / "inner" / "record.json").write_text("{}", encoding="utf-8")
    (root / "keystore").mkdir()
    (root / "keystore" / "master").write_text("key", encoding="utf-8")
    (root / "models").mkdir()


def test_the_first_start_clears_the_old_state_and_keeps_the_rest(tmp_path):
    old_state(tmp_path)
    cleared = state_reset.apply(tmp_path)
    assert sorted(cleared) == sorted(state_reset.CLEARED)
    assert not any((tmp_path / name).exists() for name in state_reset.CLEARED)
    assert (tmp_path / "keystore" / "master").read_text(encoding="utf-8") == "key" and (tmp_path / "models").is_dir()
    assert not state_reset.pending(tmp_path)


def test_a_second_start_clears_nothing_it_was_given_since(tmp_path):
    old_state(tmp_path)
    state_reset.apply(tmp_path)
    (tmp_path / "jobs" / "new").mkdir(parents=True)
    assert state_reset.apply(tmp_path) == []
    assert (tmp_path / "jobs" / "new").is_dir()


def test_a_state_root_with_nothing_in_it_only_gets_the_mark(tmp_path):
    root = tmp_path / "fresh"
    assert state_reset.apply(root) == []
    assert (root / state_reset.MARK).read_text(encoding="utf-8").strip() == state_reset.GENERATION


def test_a_running_job_makes_the_reset_wait_and_the_next_start_does_it(tmp_path):
    old_state(tmp_path)
    store = tmp_path / "jobs"
    job = jobs.save(jobs.Job(kind="command", argv=("sleep", "1"), home=store))
    run = jobs.begin(job, pid=os.getpid())
    assert state_reset.apply(tmp_path) == []
    assert (tmp_path / "cards" / "inner" / "record.json").exists() and state_reset.pending(tmp_path)
    jobs.finish(run, "done")
    assert "cards" in state_reset.apply(tmp_path)
    assert not (tmp_path / "jobs").exists()


def test_every_retired_folder_of_the_contract_is_cleared():
    rows = tomllib.loads((REPO / "contracts" / "state-folders.toml").read_text(encoding="utf-8"))["folder"]
    assert {row["name"] for row in rows if row.get("retired")} <= set(state_reset.CLEARED)
