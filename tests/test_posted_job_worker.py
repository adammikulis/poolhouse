"""Workers select queued allocations of their model, hold a slot only while they run one, and persist proposals on the board."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from jobboard_kit import board, slot_of
from node_kit import node_binary, workspace_node  # noqa: F401

from poolhouse.board.client import Denied
from poolhouse.workspace import (
    job_runtime,
    job_scheduler,
    job_worker,
    localagent as la,
    localslot,
)

__all__ = ['board']


def test_actual_board_assignment_proposal_and_no_repeat(board):
    allocation = job_worker.assigned(board.child, board.runner)
    assert allocation['allocation_id'] == board.allocation['allocation_id'] and allocation['job'] == board.task['id']

    def run(task, project, stopped, checkpoint):
        assert str(project) == str(Path(board.allocation['project']).resolve())
        checkpoint({'summary': 'Native tool completed', 'commit': 'a' * 40})
        return {'artifacts': {'result.md': 'a' * 64},
                'checks': [{'name': 'Harness returned', 'passed': True}],
                'summary': 'Proposed work', 'provenance': {'commit': 'a' * 40}}
    proposal = job_runtime.execute(board.child, board.base, board.task['id'], allocation['allocation_id'], run)
    task = board.board.get(board.task['id'])
    assert task['state'] == 'review'
    assert task['proposal']['id'] == proposal['id']
    assert task['checkpoints'][0]['summary'] == 'Native tool completed'
    assert job_worker.assigned(board.child, board.runner) is None


def test_actual_board_block_does_not_reenter_worker(board):
    def run(*_):
        raise RuntimeError('Approval expired')
    job_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)
    task = board.board.get(board.task['id'])
    assert task['state'] == 'blocked'
    assert task['blocked_reason'] == 'Approval expired'
    assert job_worker.assigned(board.child, board.runner) is None


def test_an_allocation_is_for_the_worker_on_the_model_it_runs(board):
    assert job_worker.assigned(board.child, replace(board.runner, model='gemma')) is None
    assert job_worker.assigned(board.child, board.runner)['allocation_id'] == board.allocation['allocation_id']


def test_scheduler_allocates_to_a_worker_that_holds_no_slot_and_the_claim_needs_one(board):
    localslot.release(board.child, slot_of(board))
    allocation = job_scheduler.assign_next(board.parent, board.base, board.worker_id)
    assert allocation['allocation_id'] != board.allocation['allocation_id'] and allocation['model'] == 'qwen'
    with pytest.raises(Denied, match='holds no active lease'):
        board.work.claim(board.task['id'], allocation['allocation_id'])
    assert localslot.acquire(board.child, board.runner)
    board.work.claim(board.task['id'], allocation['allocation_id'])
    assert board.board.get(board.task['id'])['state'] == 'working'
    ids = [row['id'] for row in board.board.get(board.task['id'])['allocations']]
    assert board.allocation['allocation_id'] in ids and allocation['allocation_id'] in ids


def plumbed(board, monkeypatch, tmp_path, slept):
    """The worker's loop with no model server behind it and ``slept`` called where it waits, which then stops it."""
    stop = tmp_path / 'stop'
    held = job_worker.localloop.Held(None, {'id': 'native-grant'}, lambda: None)
    monkeypatch.setattr(job_worker.la, 'stop_file', lambda *_: stop)
    monkeypatch.setattr(job_worker.localloop, 'lease_model', lambda *_: held)
    monkeypatch.setattr(job_worker, 'time', SimpleNamespace(sleep=lambda _: (slept(), stop.touch())))


def test_a_worker_holds_a_slot_only_while_it_runs_a_job(board, monkeypatch, tmp_path):
    localslot.release(board.child, slot_of(board))
    during = []
    plumbed(board, monkeypatch, tmp_path, lambda: None)

    def plumbing(s, base, runner, task, run):  # plumbing only: no model answers
        during.append(slot_of(board))
        return {'artifacts': {'result.md': 'a' * 64}, 'checks': [{'name': 'Plumbing only', 'passed': True}],
                'summary': 'Plumbing only: no model ran', 'provenance': {'commit': 'a' * 40}}
    monkeypatch.setattr(job_worker.job_coding, 'perform', plumbing)
    job_worker.run(board.base, 'native-worker')
    assert during and during[0] and slot_of(board) is None
    assert board.board.get(board.task['id'])['state'] == 'review'


def test_a_worker_whose_models_slots_are_taken_waits_and_runs_nothing(board, monkeypatch, tmp_path):
    localslot.release(board.child, slot_of(board))
    assert localslot.acquire(board.session(board.node.member('rival', parent=board.lead)), board.runner)
    seen = []
    plumbed(board, monkeypatch, tmp_path, lambda: seen.append(la.status_of(board.base, 'native-worker')['state']))
    job_worker.run(board.base, 'native-worker')
    assert seen == ['waiting'] and board.board.get(board.task['id'])['state'] == 'queued'


def test_scheduler_takes_the_next_task_and_an_older_blocked_one_is_not_retried(board):
    board.work.claim(board.task['id'], board.allocation['allocation_id'])
    board.work.block(board.task['id'], 'Prior task awaiting review')
    later = board.board.submit({**board.spec, 'source_key': 'current-project'})
    allocation = job_scheduler.assign_next(board.parent, board.base, board.worker_id)
    assert allocation['job'] == later['id']
    assert allocation['project'] != str(board.source)
    assert board.board.get(later['id'])['scope']['source_project'] == str(board.source)
    board.work.claim(later['id'], allocation['allocation_id'])
    assert board.board.get(later['id'])['worker'] == board.worker_id


def test_failed_lease_cleanup_publishes_stopped_status_and_preserves_grant(board, monkeypatch):
    agent = replace(la.load(board.base, 'native-worker'), harness='claude')
    la.save(board.base, agent)

    def release():
        raise RuntimeError('Access to registered broker denied')
    held = job_worker.localloop.Held(None, {'id': 'native-grant'}, release)
    monkeypatch.setattr(job_worker.localloop, 'lease_model', lambda *_: held)
    with pytest.raises(RuntimeError, match='Access to registered broker denied') as raised:
        job_worker.run(board.base, agent.name)
    status = la.status_of(board.base, agent.name)
    assert status['state'] == 'stopped'
    assert status['lease']['id'] == 'native-grant'
    assert 'lease cleanup failed' in status['detail']
    assert 'execution configuration changed' in str(raised.value.__context__)
    assert board.board.get(board.task['id'])['state'] == 'queued'


def test_pi_worker_is_accepted_and_waits_for_a_allocation(board, monkeypatch, tmp_path):
    agent = la.load(board.base, 'native-worker')
    la.save(board.base, replace(agent, harness='pi'))
    stop = tmp_path / 'stop'
    held = job_worker.localloop.Held(None, {'id': 'native-grant'}, lambda: None)
    monkeypatch.setattr(job_worker.la, 'stop_file', lambda *_: stop)
    monkeypatch.setattr(job_worker.localloop, 'lease_model', lambda *_: held)
    monkeypatch.setattr(job_worker, 'assigned', lambda *_: None)
    monkeypatch.setattr(job_worker.time, 'sleep', lambda _: stop.touch())
    job_worker.run(board.base, agent.name)
    assert la.status_of(board.base, agent.name)['state'] == 'stopped'
