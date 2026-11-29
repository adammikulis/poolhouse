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
