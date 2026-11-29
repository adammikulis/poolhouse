import pytest

from poolhouse.workspace.task_outbox import Outbox


def event(ident, **changes):
    return {'board': 'board', 'agent': 'agent', 'task': 'task', 'run': 'run', 'event_id': ident,
            'operation': 'checkpoint', 'payload': {'summary': ident}, 'evidence': [{'entry': ident}], **changes}


def receipt(item, status='applied'):
    return {'event_id': item['event_id'], 'status': status, 'receipt_id': 'receipt'}


def test_pending_events_and_evidence_survive_reopening_in_order(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.put(event('one'))
    box.put(event('two'))
    assert Outbox(tmp_path / 'outbox').pending() == [event('one'), event('two')]


def test_event_identity_is_bound_to_every_field_even_after_acknowledgement(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.put(event('one'))
    box.replay(receipt)
    box.put(event('one'))
    with pytest.raises(ValueError, match='event id'):
        box.put(event('one', evidence=[{'entry': 'different'}]))
    assert not box.pending()


def test_interrupted_replay_keeps_unacknowledged_events(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.put(event('one'))
    box.put(event('two'))
    def send(item):
        if item['event_id'] == 'two':
            raise OSError('connection lost')
        return receipt(item)
    with pytest.raises(OSError, match='connection lost'):
        box.replay(send)
    assert Outbox(tmp_path / 'outbox').pending() == [event('two')]
    seen = []
    Outbox(tmp_path / 'outbox').replay(lambda item: (seen.append(item), receipt(item, 'stale'))[1])
    assert seen == [event('two')] and not box.pending()


def test_invalid_receipt_cannot_acknowledge_an_event(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.put(event('one'))
    with pytest.raises(ValueError, match='receipt'):
        box.replay(lambda _: {'event_id': 'other', 'status': 'applied'})
    assert box.pending() == [event('one')]


def test_new_checkpoint_can_be_saved_while_delivery_waits(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.put(event('one'))
    def send(item):
        if item['event_id'] == 'one':
            box.put(event('two'))
        return receipt(item)
    box.replay(send)
    assert box.pending() == []


def test_unacknowledged_delivery_survives_worker_process_exit(tmp_path):
    import os
    import subprocess
    import sys

    folder = tmp_path / 'outbox'
    Outbox(folder).put(event('one'))
    code = ('import os, sys; from pathlib import Path; from poolhouse.workspace.task_outbox import Outbox; '
            'Outbox(Path(sys.argv[1])).replay(lambda event: os._exit(17))')
    result = subprocess.run([sys.executable, '-c', code, str(folder)], env=os.environ.copy(), check=False)
    assert result.returncode == 17
    seen = []
    Outbox(folder).replay(lambda item: (seen.append(item), receipt(item))[1])
    assert seen == [event('one')]


def test_completed_turn_checkpoint_and_event_commit_together(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    boundary = {'conversation': 'chat-1', 'messages': [{'role': 'user', 'content': 'Build a queue'},
                {'role': 'assistant', 'content': 'Queue built'}], 'commit': 'abc', 'resumable': True}
    box.checkpoint(event('one'), boundary)
    reopened = Outbox(tmp_path / 'outbox')
    assert reopened.pending() == [event('one')]
    assert reopened.boundary('board', 'agent', 'task', 'run') == boundary
    box.checkpoint(event('one'), boundary)
    with pytest.raises(ValueError, match='event id'):
        box.checkpoint(event('one'), {**boundary, 'commit': 'changed'})


def test_receipt_requires_durable_node_entry_id(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.put(event('one'))
    with pytest.raises(ValueError, match='receipt'):
        box.replay(lambda item: {'event_id': item['event_id'], 'status': 'applied'})
    assert box.pending() == [event('one')]


def test_recovery_lists_only_latest_boundary_per_run_and_agent(tmp_path):
    box = Outbox(tmp_path / 'outbox')
    box.checkpoint(event('one'), {'phase': 'running'})
    box.checkpoint(event('two'), {'phase': 'turn_finished'})
    box.checkpoint(event('other', agent='other'), {'phase': 'running'})
    assert box.boundaries('board', 'agent') == [{'task': 'task', 'run': 'run', 'state': {'phase': 'turn_finished'}}]
