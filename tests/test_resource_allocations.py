"""Task grants are assigned by genuine parents and claimed against the node's live model slot."""
from dataclasses import replace

import pytest
from jobboard_kit import board, slot_of  # noqa: F401
from node_kit import node_binary, workspace_node  # noqa: F401

from poolhouse.board.client import Denied
from poolhouse.errors import Denied as Refused
from poolhouse.workspace import job_worker, localagent, localslot


def test_a_worker_holding_its_slot_is_allocated_and_a_changed_configuration_or_lease_is_refused(board):  # noqa: F811
    allocation = board.allocation
    assert allocation['worker'] == board.worker_id and allocation['model'] == 'qwen'
    assert allocation['execution_config']['harness'] == 'pi' and allocation['scheduler_pid']
    stored = board.board.get(board.task['id'])['allocations']
    assert [row['id'] for row in stored] == [allocation['allocation_id']]
    seen = {'task': board.task['id'], 'allocation_id': allocation['allocation_id'], 'allocations': stored}
    job_worker._verified(board.runner, seen)
    for fields in ({'model': 'other'}, {'harness': 'claude'}, {'ctx': 65536}, {'effort': 'high'},
                   {'max_effort': 'low'}, {'max_output_tokens': 16384}, {'role': 'manual'}):
        with pytest.raises(Refused, match='execution configuration changed'):
            job_worker._verified(replace(board.runner, **fields), seen)
    with pytest.raises(Refused, match='configuration changed'):
        job_worker._verified(board.runner, {**seen, 'allocation_id': 'another'})


def test_the_claim_needs_a_slot_of_the_allocated_model_and_any_session_of_the_board_assigns(board):  # noqa: F811
    task = board.board.submit({**board.spec, 'source_key': 'another'})['id']
    elsewhere = board.board.assign(task, board.worker_id, 'other-model', ['coding'])
    with pytest.raises(Denied, match='holds no active lease'):
        board.work.claim(task, elsewhere['allocation_id'])
    second = board.board.submit({**board.spec, 'source_key': 'a third'})['id']
    assert board.work.assign(second, board.worker_id, 'qwen', ['coding'])['model'] == 'qwen', 'no task role stands before an assignment'


def test_a_released_slot_ends_the_allocation_and_the_worker_cannot_claim(board):  # noqa: F811
    localslot.release(board.child, slot_of(board))
    with pytest.raises(Denied, match='holds no active lease'):
        board.work.claim(board.task['id'], board.allocation['allocation_id'])
    assert board.board.get(board.task['id'])['state'] == 'queued'
    assert slot_of(board) is None


def test_the_slot_of_a_model_with_no_more_is_not_given_to_a_second_session(board):  # noqa: F811
    again = localagent.load(board.base, 'native-worker')
    assert localslot.acquire(board.session(board.node.member('rival', parent=board.lead)), again) is None
