"""A job that is ready again goes on from the work of the run before it, on its branch and in its worktree, and starts from the base only when that run
changed nothing. The runner is given a computer whose servers and holders are stated (`test_cards_run.Computer`); git is real and no model is served."""

from __future__ import annotations

import pytest
from cards_kit import card, git, project, work
from test_cards_run import Computer, ended, release

from poolhouse import (
    agent_task_record as record,
    agent_task_store as store,
    cards_ledger as ledger,
    cards_run as runner,
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    found = project(tmp_path / "project")
    card(found, "junk-card")
    monkeypatch.setattr(record.jobs, "alive", lambda _kind, home: 4242)   # the runners of these records are not processes
    return found


@pytest.mark.parametrize("how", ["returned", "gave-the-model-up", "rejected-by-a-grade"])
def test_a_job_that_is_ready_again_goes_on_from_the_work_of_the_run_before_it_not_from_the_base(root, how):
    release(root)
    computer = Computer()
    host = computer.host()
    runner.step(root, host)
    if how == "gave-the-model-up":   # the run is live and someone else asks for the model: it is stopped, and its runner left its branch
        tip = work(root, store.load("run-1").commit, {"junk.txt": None})
        git(root, "update-ref", "refs/heads/agent/run-1", tip)
        computer.holders = [{"pid": 77, "label": "the app's chat"}]
        assert runner.step(root, host)[0] == "waiting"
        assert ledger.read(root)["cards"]["junk-card"]["delegate"] == ""
        computer.holders = []
        computer.now += 1000
    else:
        git(root, "update-ref", "refs/heads/agent/run-1", ended("run-1", state="failed"))   # the branch the run's runner left
        assert runner.step(root, host)[0] == "settled"
        ledger.edit(root, lambda ledger: ledger["cards"]["junk-card"].update(state="", why=""))   # what `cards retry` and a lower grade do
    kind, text = runner.step(root, host)
    words = computer.asked[-1]
    assert kind == "launched" and words[0] == "start" and "continuing the work of run-1" in text, (kind, text)
    assert words[words.index("--continue") + 1] == "run-1"


def test_a_job_whose_earlier_run_changed_nothing_starts_from_the_base(root):
    release(root)
    computer = Computer()
    host = computer.host()
    runner.step(root, host)
    ended("run-1", state="failed", changes={})
    assert runner.step(root, host)[0] == "settled"
    ledger.edit(root, lambda ledger: ledger["cards"]["junk-card"].update(state="", why=""))
    assert runner.step(root, host)[0] == "launched" and "--continue" not in computer.asked[-1]
