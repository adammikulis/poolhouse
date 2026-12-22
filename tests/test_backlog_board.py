"""A backlog job posted to the board, on a real node: the runner's own session posts each ready job once, naming the lead that released the
runner as its requester and itself as its claimant, and the request is on the board for every session of it to read. Git is real; the runner's
computer is `test_backlog_run.Computer`. No model is served or asked."""

from __future__ import annotations

import dataclasses
import hashlib
import types

import pytest
from agent_job_kit import said
from backlog_kit import project as spec_project, spec
from test_backlog_run import Computer

from poolhouse import (
    agent_job_record,
    backlog,
    backlog_keep,
    backlog_ledger,
    backlog_run,
)
from poolhouse.board import public
from poolhouse.board.jobs import Jobs
from poolhouse.workspace import job_scheduler

pytest_plugins = ["node_kit", "agent_job_kit"]


@pytest.fixture
def released(lead_node):
    """A node, its lead, a project with one ready job, and the release of it on the node's own board; the runner's real session on it."""
    node, lead, checkout = lead_node
    root = spec_project(checkout.resolve())
    spec(root, "junk-job")
    made = released_on(root, lead.name, node.board)
    return node, lead, root, made, backlog_keep.runner_session(made, root, {})


def released_on(root, lead, board):
    """The release of every job the project holds, by ``lead``, on ``board``."""
    made = {"lead": lead, "board": board, "tiers": [], "hold": hashlib.sha256(b"").hexdigest()[:16],
            "jobs": {each.id: backlog_run.spec_digest(root, each) for each in backlog.load(root)[0]}}
    backlog_ledger.edit(root, lambda ledger: ledger.update(release=made, hold=""))
    return made


def on_the_board(runner):
    return public.Board(runner).jobs()


def test_a_job_is_posted_to_the_board_with_its_lead_as_requester_and_the_runner_as_claimant(released):
    _node, lead, root, made, runner = released
    [found] = [each for each in backlog.load(root)[0] if each.id == "junk-job"]
    posted = backlog_run.post_job(runner, made, root, found)
    assert posted["requester"] == lead.name and posted["claimant"] == runner.named != lead.name
    [row] = on_the_board(runner)
    assert row.ref == posted["job"] and row.created_by == runner.named and row.title == found.title and row.state == "queued"
    assert found.check in row.acceptance[0], "the board says what the work is checked by"
    assert backlog_run.post_job(runner, made, root, found)["job"] == posted["job"], "a second post names the same request"
    assert len(on_the_board(runner)) == 1


def test_a_posted_backlog_job_is_the_runners_and_no_other_registered_worker_takes_it(released):
    _node, lead, root, made, runner = released
    [found] = [each for each in backlog.load(root)[0] if each.id == "junk-job"]
    posted = backlog_run.post_job(runner, made, root, found)
    assert Jobs(runner).get(posted["job"])["assignees"] == [runner.named], "the board job is the runner's own run of it"
    another = types.SimpleNamespace(identity="another-worker", profile="coding")
    assert job_scheduler._ready(Jobs(runner).list()["jobs"], another, lead.name, "any-model", "") == [], "a worker would run it a second time"


def test_the_runner_posts_the_ready_job_once_before_it_starts_it(released, monkeypatch, capsys):
    monkeypatch.setattr(agent_job_record, "alive", lambda _name: True)   # the stand-in agent's record is no process
    node, lead, root, _made, runner = released
    computer = Computer()
    computer.board = node.board
    host = dataclasses.replace(computer.host(), post=None, session=lambda _release, _root: runner)   # the board and its session are the real ones
    kind, text = backlog_run.step(root, host)
    assert kind == "launched", text + said(capsys)
    posted = backlog_ledger.read(root)["jobs"]["junk-job"]["posted"]
    assert posted["requester"] == lead.name and posted["claimant"] == runner.named
    assert [row.ref for row in on_the_board(runner)] == [posted["job"]]
    assert backlog_run.step(root, host)[0] == "running", "its agent is going"
    assert len(on_the_board(runner)) == 1, "nothing is posted twice"


def test_a_board_that_refuses_the_post_holds_the_runner_and_starts_nothing(released):
    node, _lead, root, _made, _runner = released
    computer = Computer()
    computer.board = node.board

    def refuse(_root, _spec):
        raise RuntimeError("the node said no")

    host = dataclasses.replace(computer.host(), post=refuse)
    kind, text = backlog_run.step(root, host)
    assert kind == "held" and "could not be posted to the board" in text, text
    assert computer.asked == [], "no agent was started"
