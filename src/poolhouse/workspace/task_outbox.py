"""Durable ordered task events awaiting delivery to the node."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from poolhouse.lock import only_one
from poolhouse.platform import private_dir

_FIELDS = {'board', 'agent', 'task', 'run', 'event_id', 'operation', 'payload', 'evidence'}


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _event(value: dict[str, Any]) -> str:
    if type(value) is not dict or set(value) != _FIELDS:
        raise ValueError('task event has unsupported fields')
    if any(type(value[key]) is not str or not value[key] for key in _FIELDS - {'payload', 'evidence'}):
        raise ValueError('task event identity and operation must be nonempty strings')
    if type(value['payload']) is not dict or type(value['evidence']) is not list:
        raise ValueError('task event needs an object payload and evidence list')
    return _encode(value)


class Outbox:
    """Store task events and receipts in their original order."""

    def __init__(self, directory: Path) -> None:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not private_dir(directory):
            raise OSError('could not make task outbox private')
        self.path = directory / 'events.sqlite3'
        with closing(self._connect()) as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (sequence INTEGER PRIMARY KEY, board TEXT NOT NULL, '
                       'event_id TEXT NOT NULL, agent TEXT NOT NULL, task TEXT NOT NULL, run TEXT NOT NULL, '
                       'event TEXT NOT NULL, boundary TEXT, receipt TEXT, UNIQUE(board, event_id))')

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, isolation_level=None)
        db.execute('PRAGMA synchronous=EXTRA')
        db.execute('PRAGMA fullfsync=ON')
        return db

    def put(self, event: dict[str, Any]) -> None:
        """Persist an event, rejecting reuse of its identity for different content."""
        self._put(event, None)

    def checkpoint(self, event: dict[str, Any], boundary: dict[str, Any]) -> None:
        """Persist a task event and its completed conversation boundary together."""
        if type(boundary) is not dict:
            raise ValueError('task boundary must be an object')
        self._put(event, _encode(boundary))

    def _put(self, event: dict[str, Any], boundary: str | None) -> None:
        encoded = _event(event)
        with closing(self._connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT event, boundary FROM events WHERE board=? AND event_id=?',
                             (event['board'], event['event_id'])).fetchone()
            if old is not None:
                if old != (encoded, boundary):
                    raise ValueError('event id is already bound to different content')
            else:
                db.execute('INSERT INTO events (board, event_id, agent, task, run, event, boundary) '
                           'VALUES (?, ?, ?, ?, ?, ?, ?)',
                           (event['board'], event['event_id'], event['agent'], event['task'], event['run'],
                            encoded, boundary))
            db.commit()

    def boundary(self, board: str, agent: str, task: str, run: str) -> dict[str, Any] | None:
        """Return the last persisted conversation boundary for this run."""
        with closing(self._connect()) as db:
            row = db.execute('SELECT boundary FROM events WHERE board=? AND agent=? AND task=? AND run=? '
                             'AND boundary IS NOT NULL ORDER BY sequence DESC LIMIT 1',
                             (board, agent, task, run)).fetchone()
        return json.loads(row[0]) if row else None

    def boundaries(self, board: str, agent: str) -> list[dict[str, Any]]:
        """Return the latest saved boundary for each of this agent's runs."""
        with closing(self._connect()) as db:
            rows = db.execute(
                'SELECT task, run, boundary FROM events e WHERE board=? AND agent=? AND boundary IS NOT NULL '
                'AND sequence=(SELECT MAX(sequence) FROM events x WHERE x.board=e.board AND x.agent=e.agent '
                'AND x.task=e.task AND x.run=e.run AND x.boundary IS NOT NULL) ORDER BY sequence',
                (board, agent)).fetchall()
        return [{'task': task, 'run': run, 'state': json.loads(state)} for task, run, state in rows]

    def outcome(self, board: str, agent: str, task: str, run: str) -> str | None:
        """Return the delivery disposition of this run's terminal event."""
        with closing(self._connect()) as db:
            rows = db.execute('SELECT event, receipt FROM events WHERE board=? AND agent=? AND task=? AND run=? '
                              'ORDER BY sequence DESC', (board, agent, task, run)).fetchall()
        for event, receipt in rows:
            if json.loads(event)['operation'] in ('submit', 'block'):
                if receipt is None:
                    return 'pending'
                saved = json.loads(receipt)
                return saved.get('disposition') or saved['status']
        return None

    def receipt(self, board: str, event_id: str) -> dict[str, Any] | None:
        """Return the node receipt of a delivered event."""
        with closing(self._connect()) as db:
            row = db.execute('SELECT receipt FROM events WHERE board=? AND event_id=?', (board, event_id)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def pending(self) -> list[dict[str, Any]]:
        """Return undelivered events in insertion order."""
        with closing(self._connect()) as db:
            rows = db.execute('SELECT event FROM events WHERE receipt IS NULL ORDER BY sequence').fetchall()
        return [json.loads(row[0]) for row in rows]

    def replay(self, send: Callable[[dict[str, Any]], dict[str, Any]]) -> list[dict[str, Any]]:
        """Deliver pending events in order and retain acknowledged receipts."""
        results = []
        with only_one(self.path.with_suffix('.replay.lock')):
            while True:
                with closing(self._connect()) as db:
                    row = db.execute('SELECT sequence, event FROM events WHERE receipt IS NULL ORDER BY sequence LIMIT 1').fetchone()
                if row is None:
                    return results
                event = json.loads(row[1])
                receipt = send(event)
                if (type(receipt) is not dict or receipt.get('event_id') != event['event_id']
                        or receipt.get('status') not in ('applied', 'duplicate', 'stale', 'unverified')
                        or not isinstance(receipt.get('receipt_id'), str) or not receipt['receipt_id']):
                    raise ValueError('node returned an invalid task event receipt')
                with closing(self._connect()) as db:
                    db.execute('BEGIN IMMEDIATE')
                    db.execute('UPDATE events SET receipt=? WHERE sequence=?', (_encode(receipt), row[0]))
                    db.commit()
                results.append({'run': event['run'], 'task': event['task'], 'receipt': receipt})
