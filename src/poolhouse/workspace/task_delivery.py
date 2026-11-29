"""Persist and deliver a task agent's events."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from poolhouse.workspace.task_outbox import Outbox


class Delivery:
    """Queue events for one authenticated agent on one board."""

    def __init__(self, path: Path, board: str, agent: str, tasks: Any) -> None:
        if not board or not agent:
            raise ValueError('task delivery requires a board and agent identity')
        self.outbox, self.board, self.agent, self.tasks = Outbox(path), board, agent, tasks

    def record(self, task: str, run: str, content: dict[str, Any], *, boundary: dict[str, Any] | None = None) -> str:
        """Persist one event and optionally its completed conversation boundary."""
        if type(content) is not dict or set(content) != {'operation', 'payload', 'evidence'}:
            raise ValueError('task event content requires operation, payload and evidence')
        ident = uuid4().hex
        event = {'board': self.board, 'agent': self.agent, 'task': task, 'run': run, 'event_id': ident,
                 **content}
        if boundary is None:
            self.outbox.put(event)
        else:
            self.outbox.checkpoint(event, boundary)
        return ident

    def boundary(self, task: str, run: str) -> dict[str, Any] | None:
        """Return this run's latest saved conversation boundary."""
        return self.outbox.boundary(self.board, self.agent, task, run)

    def flush(self) -> list[dict[str, Any]]:
        """Send queued events until the node refuses or every event has a receipt."""
        def send(event: dict[str, Any]) -> dict[str, Any]:
            if event['board'] != self.board or event['agent'] != self.agent:
                raise ValueError('task event identity does not match this delivery')
            return self.tasks.event({**{key: event[key] for key in ('task', 'run', 'event_id', 'operation', 'payload')},
                                     'evidence': {'entries': event['evidence']}})
        return self.outbox.replay(send)
