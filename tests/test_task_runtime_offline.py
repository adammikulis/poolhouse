"""Task delivery plumbing with an isolated node; no model is invoked."""

from node_kit import node_binary, workspace_node  # noqa: F401
from taskboard_kit import board  # noqa: F401

from poolhouse.board.tasks import Tasks
from poolhouse.workspace import task_runtime


def test_a_task_finishes_and_keeps_events_when_node_delivery_is_offline(board, monkeypatch):  # noqa: F811
    def unavailable(*_args):
        raise OSError('connection unavailable')
    monkeypatch.setattr(Tasks, 'event', unavailable, raising=False)
    def run(_task, context):
        _project, stopped, checkpoint, _boundary = context
        checkpoint({'summary': 'Tool completed'})
        assert not stopped()
        return {'summary': 'Completed', 'artifacts': {'report.md': 'a' * 64},
                'checks': [{'name': 'Done', 'passed': True}]}
    result = task_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)
    assert result['state'] == 'pending_sync'
    delivery = task_runtime.delivery(board.child, board.base)
    assert [item['operation'] for item in delivery.outbox.pending()] == ['checkpoint', 'submit']


def test_reconnection_replays_checkpoints_and_submission_to_the_node(board, monkeypatch):  # noqa: F811
    original = Tasks.event
    online = False
    def send(self, event):
        if not online:
            raise OSError('connection unavailable')
        return original(self, event)
    monkeypatch.setattr(Tasks, 'event', send)
    def run(_task, context):
        _project, stopped, checkpoint, _boundary = context
        checkpoint({'summary': 'Tool completed'})
        assert not stopped()
        return {'summary': 'Completed', 'artifacts': {'report.md': 'a' * 64},
                'checks': [{'name': 'Done', 'passed': True}]}
    result = task_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)
    assert result['state'] == 'pending_sync'
    online = True
    task_runtime.delivery(board.child, board.base).flush()
    task = board.board.get(board.task['id'])
    assert task['state'] == 'review'
    assert task['checkpoints'][0]['summary'] == 'Tool completed'
    assert task['proposal']['summary'] == 'Completed'


def test_a_failure_during_an_outage_is_queued_for_reconnection(board, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Tasks, 'event', lambda *_: (_ for _ in ()).throw(OSError('offline')), raising=False)
    def run(*_):
        raise RuntimeError('Tool failed')
    result = task_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)
    assert result['state'] == 'pending_sync'
    events = task_runtime.delivery(board.child, board.base).outbox.pending()
    assert events[-1]['operation'] == 'block' and events[-1]['payload']['reason'] == 'Tool failed'
