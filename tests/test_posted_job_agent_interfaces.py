"""Authenticated agent interfaces operate on tasks without granting authority."""

import json
from types import SimpleNamespace

import pytest
from job_kit import accepted, board, proposed

from poolhouse import isolation, mcp
from poolhouse.board.client import Denied
from poolhouse.board.session import AGENT_ENV
from poolhouse.caller import AgentRefused
from poolhouse.memory import vault
from poolhouse.workspace import job_cli, job_outcomes, tools

__all__ = ['board']

pytest_plugins = ["node_kit"]


def actor(monkeypatch, who):
    monkeypatch.setenv(AGENT_ENV, who.name)


def test_cli_lists_and_reads_task_with_fixed_actor(board):
    result = board.node.cli('jobs', '--json', who=board.worker)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['jobs'][0]['id'] == board.task['id']
    result = board.node.cli('job', board.task['id'], '--json', who=board.worker)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['acceptance'] == ['Replay passes']
    result = board.node.cli('jobs', '--json')
    assert result.returncode == 3


def test_mcp_claim_checkpoint_submit_and_pending_review_share_actual_board(board, monkeypatch):
    actor(monkeypatch, board.worker)
    tools.workspace_job_claim(board.task['id'], board.allocation['allocation_id'])
    tools.workspace_job_heartbeat(board.task['id'])
    tools.workspace_job_checkpoint(board.task['id'], {'summary': 'Native replay collected'})
    tools.workspace_job_finish(board.task['id'], {'artifacts': {'replay.json': 'a' * 64},
                                                   'checks': [{'name': 'Worker check', 'passed': True}]})
    assert tools.workspace_job(board.task['id'])['checkpoints'][0]['summary'] == 'Native replay collected'
    actor(monkeypatch, board.lead)
    def locked(*args):
        raise vault.KeyUnavailable('isolated locked ledger')
    monkeypatch.setattr(job_outcomes.job_credit, 'verify_on_board', locked)
    board.jobs(board.lead).scope(board.task['id'], {'state': 'reserved'})
    result = tools.workspace_job_review(board.task['id'], accepted())
    assert result['outcome'] == 'accepted' and result['credit']['state'] == 'pending'
    # the task has a worktree, so it is accepted and only cleanup that proves the landing completes it
    assert tools.workspace_job(board.task['id'])['state'] == 'accepted'
    assert tools.workspace_job_credit(board.task['id'])['state'] == 'pending'


@pytest.mark.redteam
def test_mcp_cannot_self_review_or_claim_forged_resource(board, monkeypatch):
    actor(monkeypatch, board.worker)
    with pytest.raises(Denied):
        tools.workspace_job_claim(board.task['id'], 'foreign-allocation')
    assert tools.workspace_job(board.task['id'])['state'] == 'queued'
    tools.workspace_job_claim(board.task['id'], board.allocation['allocation_id'])
    tools.workspace_job_finish(board.task['id'], {'artifacts': {'replay.json': 'a' * 64},
                                                   'checks': [{'name': 'Worker check', 'passed': True}]})
    with pytest.raises(Denied):
        tools.workspace_job_review(board.task['id'], accepted())
    assert tools.workspace_job(board.task['id'])['state'] == 'review'


def test_mcp_exports_native_task_schemas_without_actor_or_permission_fields():
    listed = {tool.public()['name']: tool.public() for tool in mcp.TOOLS}
    for name in tools.HINTS:
        if name.startswith('workspace_job'):
            assert 'token' not in listed[name]['inputSchema']['properties']
            assert 'actor' not in listed[name]['inputSchema']['properties']
    assert 'workspace_job_submit' not in listed
    assert listed['workspace_jobs']['annotations']['readOnlyHint']
    assert not listed['workspace_job_review']['annotations']['readOnlyHint']


@pytest.mark.redteam
def test_native_cli_review_stdin_preserves_independent_authority(board):
    proposed(board)
    refused = board.node.cli('job-review', board.task['id'], '-', '--json', who=board.worker, stdin=json.dumps(accepted()))
    assert refused.returncode == 3
    assert board.jobs(board.lead).get(board.task['id'])['state'] == 'review'
    malformed = board.node.cli('job-review', board.task['id'], '-', '--json', who=board.lead, stdin='[]')
    assert malformed.returncode != 0
    assert board.jobs(board.lead).get(board.task['id'])['review'] is None
    result = board.node.cli('job-review', board.task['id'], '-', '--json', who=board.lead, stdin=json.dumps(accepted()))
    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response['outcome'] == 'accepted'
    assert response['credit']['state'] == 'pending'
    assert board.jobs(board.lead).get(board.task['id'])['state'] == 'completed'


def test_only_an_attended_session_posts_a_job_it_calls_its_own_words(board, monkeypatch):
    submit = next(handler for name, _, _, handler in job_cli.TABLE if name == 'job-submit')
    lead = board.node.session(board.lead)

    def post(**more):
        spec = {'title': 'Tidy the parser', 'acceptance': ['Tests pass'], **more}
        return submit(SimpleNamespace(payload=json.dumps(spec)), lead)
    assert post(origin='own', source_key='mine')['origin'] == 'own'
    monkeypatch.setattr(isolation.ancestry, 'unattended', lambda: True)
    with pytest.raises(AgentRefused):
        post(origin='own', source_key='nobody')
    assert post(source_key='quoted')['boxed'] is True
    with pytest.raises(ValueError, match='origin is own or outside'):
        post(origin='person')
