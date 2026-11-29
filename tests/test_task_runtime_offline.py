"""Task delivery plumbing with an isolated node; no model is invoked."""

from node_kit import node_binary, workspace_node  # noqa: F401
from taskboard_kit import board  # noqa: F401

from poolhouse.board.tasks import Tasks
from poolhouse.workspace import task_runtime


def test_a_task_finishes_and_keeps_events_when_node_delivery_is_offline(board, monkeypatch):  # noqa: F811
    def unavailable(*_args):
        raise OSError('connection unavailable')
    monkeypatch.setattr(Tasks, 'event', unavailable, raising=False)
    def run(_task, _project, stopped, checkpoint):
        checkpoint({'summary': 'Tool completed'})
        assert not stopped()
        return {'summary': 'Completed', 'artifacts': {'report.md': 'a' * 64},
                'checks': [{'name': 'Done', 'passed': True}]}
    result = task_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)
    assert result['state'] == 'pending_sync'
    delivery = task_runtime.delivery(board.child, board.base)
    assert [item['operation'] for item in delivery.outbox.pending()] == ['checkpoint', 'submit']
