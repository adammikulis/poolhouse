"""The daily check `local-compute-used` reads what the backlog runner keeps in the ledger (never its log) and fails when the owner's local compute
had work and did not do it. The projects are toy repositories with real jobs in isolated state; the installed models are a list the check is
asked about, as the round-trip check's are (no model is run)."""

from __future__ import annotations

import os
import time
import types
from pathlib import Path

import pytest
from backlog_kit import project, spec
from test_backlog_run import release

from poolhouse import (
    agent_job_record,
    backlog,
    backlog_keep,
    backlog_ledger,
    daily_checks,
    jobs,
    paths,
    runtime_store,
)
from poolhouse.schedule import checks, local_compute, steps

DAY = local_compute.DAY_S
INSTALLED = [types.SimpleNamespace(path=Path("/models/Qwen4-35B-A3B-UD-Q6_K_XL.gguf"))]


def used(root: Path, at: float, *, models=lambda: INSTALLED, runner=lambda: True, told: list | None = None):
    return local_compute.used(projects=lambda: [root], now=lambda: at, runner=runner, models=models,
                              tell=lambda failures: (told if told is not None else []).append(dict(failures)))


def came_to(root: Path, job: str, at: float, *, agent: str = "run-1", outcome: str = "done") -> None:
    """An agent of the backlog job ``job`` of ``root`` ran and ended at ``at``, as the job store keeps it."""
    agent_job_record.save(agent_job_record.AgentJob(agent, "lead-1", "board", "task", str(root), "Plumbing-Q4.gguf", source=str(root),
                                                  spec=job))
    stored = jobs.save(jobs.Job(kind=agent_job_record.KIND, id=agent, argv=("plumbing",), requester="lead-1"))
    jobs.finish(jobs.begin(stored, now=at - 10), outcome, now=at)


@pytest.fixture
def root(tmp_path):
    return project(tmp_path / "project")


def test_the_check_is_one_of_the_daily_checks_in_a_job_file_of_its_own_and_the_scheduled_page_lists_it(tmp_path):
    assert "local-compute-used" in checks.names()
    [found] = steps.parse((checks.DAILY / "compute.toml").read_text(encoding="utf-8"), base=tmp_path)
    assert found["check"] == "local-compute-used"
    assert daily_checks.names_in("compute") == ["local-compute-used"]
    assert any(row["name"] == "local-compute-used" and row["state"] == "pending" for row in daily_checks.report())


def test_a_job_that_ended_in_the_last_day_is_ok_and_one_that_ended_before_it_is_not_enough_when_jobs_are_ready(root):
    spec(root, "junk-job")
    release(root)
    at = time.time()
    came_to(root, "junk-job", at - 3600)
    state, why = used(root, at)
    assert state == "ok" and "junk-job came to done" in why, why
    told: list = []
    at += DAY
    state, why = used(root, at, told=told)
    assert state == "failed" and "1 job(s) ready (junk-job)" in why and "no job ended in 24 h" in why and "the runner is running" in why
    assert told == [{root: why}], "a failure is told to the leads"
    assert "the runner is not running" in used(root, at, runner=lambda: False)[1]


def test_jobs_ready_and_never_run_fail_but_not_where_the_job_model_is_not_installed(root):
    spec(root, "junk-job")
    release(root)
    assert used(root, time.time())[0] == "failed"
    state, why = used(root, time.time(), models=lambda: [])
    assert state == "skipped" and "is not installed here" in why


def test_a_queue_with_nothing_ready_is_ok_because_no_job_was_due(root):
    spec(root, "junk-job")
    spec(root, "late-job", after='["junk-job"]')
    release(root)
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"].update({"junk-job": {"state": "review", "agent": "run-1"}}))
    state, why = used(root, time.time())
    assert state == "ok" and "no job is ready" in why and "1 review" in why


def test_a_job_that_is_running_is_ok(root):
    spec(root, "junk-job")
    release(root)
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"].update({"junk-job": {"state": "running", "agent": "run-1"}}))
    assert used(root, time.time())[1].startswith("job junk-job is running")


def test_the_last_run_is_the_newest_ended_run_of_an_agent_of_a_job_of_this_project(root, tmp_path):
    at = time.time()
    assert backlog_ledger.ran(root) == {}
    came_to(tmp_path / "other", "junk-job", at, agent="run-elsewhere")
    came_to(root, "junk-job", at - 60, agent="run-stopped", outcome="stopped")
    assert backlog_ledger.ran(root) == {}, "another project's run and a stopped one are no outcome of this one's work"
    came_to(root, "junk-job", at - 3600, agent="run-old")
    came_to(root, "late-job", at - 1800, agent="run-new", outcome="failed")
    assert backlog_ledger.ran(root) == {"at": pytest.approx(at - 1800), "spec": "late-job", "state": "failed"}
    backlog_ledger.edit(root, lambda ledger: ledger["jobs"].update({"late-job": {"state": "review", "agent": "run-new"}}))
    assert backlog_ledger.ran(root)["state"] == "review", "what the job came to, where the ledger says it of this agent"


def test_an_empty_queue_is_ok_for_a_day_and_then_fails_with_stock_the_queue(root):
    at = time.time()
    assert used(root, at)[0] == "ok"
    assert used(root, at + DAY - 60)[0] == "ok"
    state, why = used(root, at + DAY + 60)
    assert state == "failed" and why.startswith("no jobs written: stock the queue")
    came_to(root, "junk-job", at + DAY)
    assert used(root, at + DAY + 60)[0] == "ok", "it worked a minute ago and ran dry"


def test_a_hold_file_that_holds_with_a_reason_older_than_a_day_fails_and_a_fresh_one_does_not(root):
    spec(root, "junk-job")
    hold = root / backlog.HOLD
    hold.parent.mkdir(parents=True, exist_ok=True)
    hold.write_text("The owner ordered no work until the speed changes land.\n", encoding="utf-8")
    at = time.time()
    state, why = used(root, at)
    assert state == "ok" and "held for 0 h" in why and "speed changes" in why
    os.utime(hold, (at - 3 * DAY, at - 3 * DAY))
    state, why = used(root, at)
    assert state == "failed" and "held for 72 h" in why and "speed changes" in why


def test_a_runner_no_lead_has_released_fails_after_a_day_with_its_reason(root):
    spec(root, "junk-job")
    at = time.time()
    assert used(root, at)[0] == "ok"
    state, why = used(root, at + DAY + 60)
    assert state == "failed" and "no lead has released the runner" in why


def test_a_lead_hold_is_dated_by_the_hold_and_the_ledger_keeps_it(root):
    spec(root, "junk-job")
    release(root)
    at = time.time()
    backlog_ledger.hold(root, "waiting for the model", at - 2 * DAY)
    assert backlog_ledger.read(root)["held_at"] == at - 2 * DAY
    state, why = used(root, at)
    assert state == "failed" and "waiting for the model" in why and "held for 48 h" in why


def test_no_known_project_is_a_skip_with_its_reason():
    state, why = local_compute.used(projects=lambda: [], tell=lambda _failures: None)
    assert state == "skipped" and "no project with a job queue" in why


def test_the_projects_are_the_ledgers_the_runner_keeps(root):
    assert backlog_ledger.known() == []
    release(root)
    assert backlog_ledger.known() == [root.resolve()]


class Board:
    def __init__(self) -> None:
        self.name = "the-runner"
        self.live = [types.SimpleNamespace(name="lead-one", parent="", harness="claude-code", retired=False),
                     types.SimpleNamespace(name="the-runner", parent="", harness=backlog_keep.HARNESS, retired=False)]
        self.posts: list[tuple[str, str, str]] = []

    def agents(self):
        return self.live

    def post(self, to: str, kind: str, body: str, subject: str = "") -> dict:
        self.posts.append((to, kind, body))
        return {"seq": len(self.posts), "subject": subject}


def test_a_failure_is_sent_once_to_each_live_lead_as_a_task_through_the_runners_own_session(root, monkeypatch):
    spec(root, "junk-job")
    release(root)
    board = Board()
    monkeypatch.setattr(backlog_keep, "runner_session", lambda _release, _root, _cache: board)
    came_to(root, "junk-job", time.time() - 2 * DAY)
    state, _why = local_compute.used(projects=lambda: [root], runner=lambda: True, models=lambda: INSTALLED)
    assert state == "failed"
    [(to, kind, body)] = board.posts
    assert (to, kind) == ("lead-one", "task") and "local-compute-used" in body and "junk-job" in body


def test_an_empty_queue_that_was_stocked_and_ran_is_timed_afresh_when_it_runs_dry_again(root):
    at = time.time()
    assert used(root, at)[0] == "ok"   # empty on day 1: the clock starts
    spec(root, "junk-job")
    release(root)
    came_to(root, "junk-job", at + 3600)
    assert used(root, at + DAY)[0] == "ok", "stocked, and a job ended"
    (root / backlog.FOLDER / "junk-job.toml").unlink()
    state, why = used(root, at + 10 * DAY)
    assert state == "ok" and "empty since" in why, "empty again ten days later: not empty for 240 h"
    assert used(root, at + 11 * DAY + 60)[0] == "failed", "and a day of that fails"


def test_a_runner_held_released_and_held_again_for_the_same_reason_is_timed_afresh(root):
    spec(root, "junk-job")
    at = time.time()
    assert used(root, at)[0] == "ok", "no lead has released it: the clock starts"
    release(root)
    came_to(root, "junk-job", at + DAY)
    assert used(root, at + DAY + 60)[0] == "ok", "released, and a job ended"
    backlog_ledger.edit(root, lambda ledger: ledger.update(release={}))
    state, why = used(root, at + 10 * DAY)
    assert state == "ok" and "held for 0 h" in why, "held again ten days later: not held for 240 h"
    assert used(root, at + 11 * DAY + 60)[0] == "failed"


def test_a_ledger_record_that_is_not_a_number_is_read_as_absent_and_the_check_still_answers(root):
    at = time.time()
    backlog_ledger.edit(root, lambda ledger: ledger.update(watch={"kind": "empty"}))
    state, why = used(root, at)
    assert state == "ok" and "no job has ended here yet" in why and "empty since" in why
    backlog_ledger.edit(root, lambda ledger: ledger.update(watch={"kind": "empty", "at": "long ago"}))
    assert used(root, at)[0] == "ok"
    assert backlog_ledger.read(root)["watch"]["at"] == at, "a watch with no usable time started afresh"


def test_an_installed_runtime_knows_the_project_it_was_built_from(root, monkeypatch):
    spec(root, "junk-job")
    monkeypatch.setattr(paths, "source_checkout", lambda: None)   # as an installed runtime's job runs: from its own folder, with no checkout
    assert local_compute._projects() == []
    runtime_store.write_state({"checkout": str(root)})
    assert local_compute._projects() == [root]
    state, why = local_compute.used(now=time.time, runner=lambda: True, models=lambda: INSTALLED, tell=lambda _failures: None)
    assert state == "ok" and "held" in why, (state, why)
