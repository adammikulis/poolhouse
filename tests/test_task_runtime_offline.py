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


def test_unverified_submission_is_retained_for_reconciliation(board, monkeypatch):  # noqa: F811
    def send(_self, event):
        return {'event_id': event['event_id'], 'status': 'unverified', 'receipt_id': 'stored'}
    monkeypatch.setattr(Tasks, 'event', send)
    def run(_task, _context):
        return {'summary': 'Completed', 'artifacts': {'report.md': 'a' * 64},
                'checks': [{'name': 'Done', 'passed': True}]}
    result = task_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)
    assert result['state'] == 'unverified'
    assert not task_runtime.delivery(board.child, board.base).outbox.pending()


def test_worker_recovers_a_completed_turn_without_running_the_harness(board):  # noqa: F811
    from pathlib import Path

    from poolhouse.workspace import task_worktrees

    tasks = Tasks(board.child)
    run_id = tasks.claim(board.task['id'], board.allocation['allocation_id'])['id']
    scope = task_worktrees.activate(board.child, tasks.get(board.task['id']))
    state = {'phase': 'turn_finished', 'project': str(Path(scope['project']).resolve())}
    queue = task_runtime.delivery(board.child, board.base)
    queue.record(board.task['id'], run_id, {'operation': 'checkpoint', 'payload': {'summary': 'Done'}, 'evidence': []},
                 boundary=state)
    calls = []
    def prepare(task, project, snapshot):
        calls.append((task['id'], str(project), snapshot['phase']))
        return {'summary': 'Recovered', 'artifacts': {'report.md': 'a' * 64}, 'checks': [{'name': 'Done', 'passed': True}]}
    task_runtime.recover(board.child, board.base, prepare)
    assert calls == [(board.task['id'], state['project'], 'turn_finished')]
    assert board.board.get(board.task['id'])['proposal']['summary'] == 'Recovered'
    task_runtime.recover(board.child, board.base, prepare)
    assert len(calls) == 1


def test_interrupted_local_run_requests_a_fresh_attempt_after_lease_expiry(board, monkeypatch):  # noqa: F811
    from pathlib import Path

    from poolhouse.workspace import task_worktrees

    tasks = Tasks(board.child)
    run_id = tasks.claim(board.task['id'], board.allocation['allocation_id'])['id']
    scope = task_worktrees.activate(board.child, tasks.get(board.task['id']))
    queue = task_runtime.delivery(board.child, board.base)
    queue.record(board.task['id'], run_id, {'operation': 'checkpoint', 'payload': {'summary': 'Started'}, 'evidence': []},
                 boundary={'phase': 'running', 'project': str(Path(scope['project']).resolve())})
    original = Tasks.get
    def expired(self, ident):
        task = original(self, ident)
        task['lease']['active'] = False
        return task
    calls = []
    monkeypatch.setattr(Tasks, 'get', expired)
    monkeypatch.setattr(Tasks, 'recover_run', lambda _self, task, run, reason: calls.append((task, run, reason)))
    task_runtime.recover(board.child, board.base, lambda *_: None)
    assert calls and calls[0][:2] == (board.task['id'], run_id)


def test_unverified_completed_run_requests_a_fresh_attempt_after_expiry(board, monkeypatch):  # noqa: F811
    def send(_self, event):
        return {'event_id': event['event_id'], 'status': 'unverified', 'receipt_id': 'stored'}
    monkeypatch.setattr(Tasks, 'event', send)
    def run(_task, context):
        context.boundary({'summary': 'Done'}, {'phase': 'turn_finished', 'project': str(context.project)})
        return {'summary': 'Completed', 'artifacts': {'report.md': 'a' * 64},
                'checks': [{'name': 'Done', 'passed': True}]}
    assert task_runtime.execute(board.child, board.base, board.task['id'], board.allocation['allocation_id'], run)['state'] == 'unverified'
    original = Tasks.get
    def expired(self, ident):
        task = original(self, ident)
        task['lease']['active'] = False
        return task
    calls = []
    monkeypatch.setattr(Tasks, 'get', expired)
    monkeypatch.setattr(Tasks, 'recover_run', lambda _self, task, run, reason: calls.append((task, run, reason)))
    task_runtime.recover(board.child, board.base, lambda *_: None)
    assert calls and calls[0][0] == board.task['id']


def test_claim_without_checkpoint_recovers_only_on_its_execution_device(board, monkeypatch):  # noqa: F811
    tasks = Tasks(board.child)
    run_id = tasks.claim(board.task['id'], board.allocation['allocation_id'])['id']
    original = Tasks.list
    def expired(self):
        result = original(self)
        task = next(item for item in result['tasks'] if item['id'] == board.task['id'])
        task['lease']['active'] = False
        return result
    calls = []
    monkeypatch.setattr(Tasks, 'list', expired)
    monkeypatch.setattr(Tasks, 'recover_run', lambda _self, task, run, reason: calls.append((task, run, reason)))
    task_runtime.recover(board.child, board.base, lambda *_: None)
    assert calls and calls[0][:2] == (board.task['id'], run_id)
    calls.clear()
    def foreign(self):
        result = expired(self)
        result['local_device'] = 'other-device'
        return result
    monkeypatch.setattr(Tasks, 'list', foreign)
    task_runtime.recover(board.child, board.base, lambda *_: None)
    assert not calls


def test_completed_checkpoint_survives_worker_process_crash(board):  # noqa: F811
    """A plumbing-only child exits abruptly; no model or live state is used."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    from poolhouse.workspace import task_worktrees

    tasks = Tasks(board.child)
    run_id = tasks.claim(board.task['id'], board.allocation['allocation_id'])['id']
    scope = task_worktrees.activate(board.child, tasks.get(board.task['id']))
    project = str(Path(scope['project']).resolve())
    queue = task_runtime.delivery(board.child, board.base)
    code = ("import os,sys; from pathlib import Path; from poolhouse.workspace.task_delivery import Delivery; "
            "box=Delivery(Path(sys.argv[1]),sys.argv[2],sys.argv[3],None); "
            "box.record(sys.argv[4],sys.argv[5],{'operation':'checkpoint','payload':{'summary':'Done'},'evidence':[]},"
            "boundary={'phase':'turn_finished','project':sys.argv[6]}); os._exit(23)")
    args = [sys.executable, '-c', code, str(queue.outbox.path.parent), board.child.board, board.child.name,
            board.task['id'], run_id, project]
    assert subprocess.run(args, env=os.environ.copy(), check=False).returncode == 23
    def prepare(_task, _project, _state):
        return {'summary': 'Recovered', 'artifacts': {'report.md': 'a' * 64}, 'checks': [{'name': 'Done', 'passed': True}]}
    task_runtime.recover(board.child, board.base, prepare)
    assert board.board.get(board.task['id'])['proposal']['summary'] == 'Recovered'
