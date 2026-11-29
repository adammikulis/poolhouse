"""Task transport plumbing: no model is invoked."""

from types import SimpleNamespace

import pytest

from poolhouse.workspace.task_delivery import Delivery


def test_offline_events_and_boundary_replay_in_order(tmp_path):
    calls = []
    online = False
    def send(event):
        task, run, event_id, operation, payload, evidence = (event[k] for k in
            ('task', 'run', 'event_id', 'operation', 'payload', 'evidence'))
        evidence = evidence['entries']
        if not online:
            raise OSError('offline')
        calls.append((task, run, operation, payload, evidence))
        return {'event_id': event_id, 'status': 'applied', 'receipt_id': 'receipt'}
    tasks = SimpleNamespace(event=send)
    delivery = Delivery(tmp_path, 'board', 'agent', tasks)
    delivery.record('task', 'run', {'operation': 'checkpoint', 'payload': {'summary': 'ready'},
                    'evidence': [{'entry': 'check'}]}, boundary={'messages': [{'role': 'user', 'content': 'work'}]})
    delivery.record('task', 'run', {'operation': 'submit', 'payload': {'summary': 'done'}, 'evidence': []})
    with pytest.raises(OSError, match='offline'):
        delivery.flush()
    assert delivery.boundary('task', 'run')['messages'][0]['content'] == 'work'
    online = True
    Delivery(tmp_path, 'board', 'agent', tasks).flush()
    assert [item[2] for item in calls] == ['checkpoint', 'submit']
    assert calls[0][4] == [{'entry': 'check'}]
    assert not delivery.outbox.pending()


def test_a_delivery_never_sends_another_agents_events(tmp_path):
    calls = []
    delivery = Delivery(tmp_path, 'board', 'agent', SimpleNamespace(event=lambda *args: calls.append(args)))
    delivery.outbox.put({'board': 'board', 'agent': 'someone-else', 'task': 'task', 'run': 'run',
                         'event_id': 'event', 'operation': 'checkpoint', 'payload': {}, 'evidence': []})
    with pytest.raises(ValueError, match='identity'):
        delivery.flush()
    assert not calls


def test_replay_returns_stale_receipts_with_their_run(tmp_path):
    tasks = SimpleNamespace(event=lambda event: {'event_id': event['event_id'], 'status': 'stale', 'receipt_id': 'receipt'})
    delivery = Delivery(tmp_path, 'board', 'agent', tasks)
    delivery.record('task', 'old-run', {'operation': 'submit', 'payload': {}, 'evidence': []})
    result = delivery.flush()
    assert result[0]['run'] == 'old-run' and result[0]['receipt']['status'] == 'stale'
