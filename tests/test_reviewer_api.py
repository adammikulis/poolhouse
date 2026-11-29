"""Node reviewer admission plumbing; no model is simulated."""

import pytest

from poolhouse.board import client

pytest_plugins = ['node_kit']


@pytest.mark.parametrize('field', ['executable', 'directory', 'base'])
def test_reviewer_request_cannot_choose_node_inputs(workspace_node, field):
    node = workspace_node
    actor = node.member('review-requester')
    with pytest.raises(client.Invalid, match='unknown param'):
        node.client.call('reviewer_start', node.board, actor.token, branch='work', commit='a' * 40,
                         task='review', **{field: 'untrusted'})


def test_reviewer_request_requires_its_own_authenticated_session(workspace_node):
    node = workspace_node
    node.member('board-owner')
    with pytest.raises(client.Denied, match='token'):
        node.client.call('reviewer_start', node.board, branch='work', commit='a' * 40, task='review')


def test_review_run_is_durable_when_runtime_is_unavailable(workspace_node, tmp_path):
    import subprocess
    import time

    repo = tmp_path / 'repository'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    node = workspace_node
    actor = node.member('review-requester')
    node.allow(actor, 'source_add')
    node.client.call('project_add', '', actor.token, id=node.board, kind='git', path=str(repo))
    run = node.client.call('reviewer_start', node.board, actor.token, branch='work', commit='a' * 40, task='Inspect the change')
    assert run['state'] == 'queued'
    other = node.member('other-requester')
    with pytest.raises(client.Denied, match='requester'):
        node.client.call('reviewer_cancel', node.board, other.token, run=run['id'])
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        state = node.client.call('reviewer_status', node.board, actor.token, run=run['id'])
        if state['state'] != 'queued':
            break
        time.sleep(.05)
    assert state['state'] == 'needs_fresh_attempt'
    assert state['outcome'] is None
