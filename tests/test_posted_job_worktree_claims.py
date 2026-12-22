"""A worker that claimed its task holds its task checkout by claims; the edit hook asks for no claim to make an ordinary edit."""

from dataclasses import replace
from pathlib import Path

import pytest
from jobboard_kit import board, worker_on  # noqa: F401
from node_kit import node_binary, workspace_node  # noqa: F401

from poolhouse import coding_policy, harnesshook
from poolhouse.board.client import Conflict
from poolhouse.board.jobs import Jobs
from poolhouse.errors import Denied
from poolhouse.net import git
from poolhouse.workspace import job_scheduler, job_worktrees, localagent

pytestmark = pytest.mark.redteam


@pytest.fixture
def native_task(board, tmp_path):  # noqa: F811
    repository, source = tmp_path / 'handoff-repository', tmp_path / 'handoff-source'
    repository.mkdir()
    git.run(['init', str(repository)])
    (repository / 'code.py').write_text('ORIGINAL = True\n')
    git.run(['add', 'code.py'], cwd=repository)
    git.run(['-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-m', 'baseline'], cwd=repository)
    git.run(['worktree', 'add', '-b', 'source', str(source)], cwd=repository)
    board.node.client.call('source_add', '', board.project_owner.token, id=board.node.board, kind='git', path=str(repository))
    localagent.save(board.base, replace(board.runner, project=str(source)))
    board.task = board.board.submit({**board.spec, 'source_key': 'native-handoff'})
    board.allocation = job_scheduler.assign_next(board.parent, board.base, board.worker_id, task=board.task['id'])
    board.scope = board.board.get(board.task['id'])['scope']
    board.project = Path(board.scope['project'])
    return board


def work(board):  # noqa: F811
    """The worker claims the task and takes its checkout, as the runtime does."""
    board.work.claim(board.task['id'], board.allocation['allocation_id'])
    job_worktrees.activate(board.child, board.work.get(board.task['id']))


def edit(board, actor):  # noqa: F811
    target = board.project / 'code.py'
    payload = {'tool_name': 'Edit', 'tool_input': {'file_path': str(target),
               'old_string': 'ORIGINAL', 'new_string': 'UPDATED'}, 'cwd': str(board.project)}
    rail = harnesshook.Rail(coding_policy.Policy(coding_policy.GUARDED), actor, [str(board.project)], ())
    result = harnesshook.pre(payload, rail)
    decision = result['hookSpecificOutput']['permissionDecision']
    if decision == 'allow':
        target.write_text(target.read_text().replace('ORIGINAL', 'UPDATED'))
    return decision


def test_the_worker_that_claimed_its_task_holds_the_checkout_and_the_edit_hook_asks_for_no_claim(native_task):
    board = native_task  # noqa: F811
    work(board)
    other = board.node.member('unrelated', parent=board.lead)
    assert edit(board, other.name) == 'allow'
    assert (board.project / 'code.py').read_text() == 'UPDATED = True\n'
    assert not [c for c in board.child.claims() if c.owner == other.name]
    (board.project / 'code.py').write_text('ORIGINAL = True\n')
    assert edit(board, board.worker_id) == 'allow'
    held = {(c.kind, c.key): c.owner for c in board.child.claims()}
    assert held[('worktree', str(board.project))] == board.worker_id
    assert held[('branch', board.scope['branch'])] == board.worker_id
    assert (board.project / 'code.py').read_text() == 'UPDATED = True\n'


def test_a_claim_of_the_parent_on_a_file_of_the_checkout_refuses_the_worker(native_task):
    board = native_task  # noqa: F811
    board.parent.claim('area', str(board.project / 'code.py'))
    board.work.claim(board.task['id'], board.allocation['allocation_id'])
    with pytest.raises(Denied, match=board.lead.name):
        job_worktrees.activate(board.child, board.work.get(board.task['id']))
    assert not [c for c in board.child.claims() if c.kind == 'worktree']
    board.parent.release('area', str(board.project / 'code.py'))
    job_worktrees.activate(board.child, board.work.get(board.task['id']))
    assert edit(board, board.worker_id) == 'allow'
    assert (board.project / 'code.py').read_text() == 'UPDATED = True\n'


def test_a_file_of_the_checkout_cannot_be_claimed_by_the_parent_while_the_worker_holds_the_checkout(native_task):
    board = native_task  # noqa: F811
    work(board)
    with pytest.raises(Conflict, match=board.worker_id):
        board.parent.claim('area', str(board.project / 'code.py'))
    assert not [c for c in board.parent.claims() if c.owner == board.lead.name and c.kind == 'area']
    assert edit(board, board.worker_id) == 'allow'
    assert (board.project / 'code.py').read_text() == 'UPDATED = True\n'


def test_a_checkout_nobody_claimed_yet_is_not_held_for_the_assigned_worker(native_task):
    board = native_task  # noqa: F811
    assert not board.project.exists() and not [c for c in board.child.claims() if c.key == str(board.project)]


def test_unassigned_task_is_open_to_any_worker_and_assignment_closes_it_to_those_of_other_parents(board):  # noqa: F811
    other, _ = worker_on(board, board.source, name='second-worker', model='other-model', parent=board.stranger)
    assigned = board.board.submit({**board.spec, 'source_key': 'assigned-task', 'assignees': [board.worker_id]})
    open_task = board.board.submit({**board.spec, 'source_key': 'open-task'})
    second = job_scheduler.assign_next(board.reviewer, board.base, other.name)
    assert second is not None and second['job'] == open_task['id']
    first = Jobs(board.parent).get(assigned['id'])
    assert first['state'] == 'queued' and [a['worker'] for a in first['assignments']] == []
    mine = job_scheduler.assign_next(board.parent, board.base, board.worker_id, task=assigned['id'])
    assert mine['job'] == assigned['id']
