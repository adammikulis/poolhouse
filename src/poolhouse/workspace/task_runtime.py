"""Execute claimed tasks with task lease heartbeats."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse.board import taskspec
from poolhouse.board.session import Session
from poolhouse.board.tasks import Tasks
from poolhouse.errors import Error
from poolhouse.workspace import task_worktrees, testruns, worktree_lifecycle
from poolhouse.workspace.task_delivery import Delivery
from poolhouse.workspace.task_run import Run


@dataclass(frozen=True)
class Settings:
    stopped: Callable[[], bool] = lambda: False
    heartbeat_s: float = 20.0
    wall_s: float | None = None


def delivery(s: Session, base: Path) -> Delivery:
    """Open the durable task delivery queue for the authenticated agent."""
    key = hashlib.sha256(f'{s.board}\0{s.name}'.encode()).hexdigest()
    return Delivery(base / 'task-events' / key, s.board, s.name, Tasks(s))


def _submission(outgoing: Delivery, task: dict, run_id: str, proposal: dict) -> str:
    fields = {key: value for key, value in proposal.items() if key != 'test_entries'}
    provenance = fields.get('provenance')
    commit = str(provenance.get('commit', '')) if isinstance(provenance, dict) else ''
    facts = testruns.evidence(proposal.get('test_entries', []), task.get('scope') or {}, commit)
    fields = taskspec.submission(fields)
    fields['usage'] = taskspec.wire_usage(fields['usage'])
    return outgoing.record(task['id'], run_id, {'operation': 'submit', 'payload': fields, 'evidence': facts})


def _checkpoint(outgoing: Delivery, task: dict, run_id: str, value: dict) -> dict:
    fields = {key: item for key, item in value.items() if key != 'test_entry'}
    facts = testruns.evidence([value['test_entry']] if 'test_entry' in value else [],
                              task.get('scope') or {}, str(fields.get('commit', '')))
    ident = outgoing.record(task['id'], run_id, {'operation': 'checkpoint', 'payload': fields, 'evidence': facts})
    return {'id': ident}


def _flush(outgoing: Delivery) -> bool:
    try:
        outgoing.flush()
    except OSError:
        return False
    return True


def _wall(task: dict, settings: Settings) -> float | None:
    limits = [value for value in (task['limits'].get('max_wall_s'), settings.wall_s) if value is not None]
    return min(limits) if limits else None


def _result(outgoing: Delivery, task_id: str, run_id: str, event_id: str, *, proposal: bool) -> dict:
    pending = {'state': 'pending_sync', 'task': task_id, 'run': run_id}
    if not _flush(outgoing):
        return pending
    receipt = outgoing.outbox.receipt(outgoing.board, event_id) or {}
    disposition = receipt.get('disposition') or receipt.get('status')
    if disposition in ('stale', 'unverified'):
        return {'state': disposition, 'task': task_id, 'run': run_id}
    try:
        task = outgoing.tasks.get(task_id)
        return task['proposal'] if proposal else task
    except OSError:
        return pending


def _blocked(outgoing: Delivery, task_id: str, run_id: str, reason: str) -> dict:
    event_id = outgoing.record(task_id, run_id, {'operation': 'block', 'payload': {'reason': reason[:2000]}, 'evidence': []})
    return _result(outgoing, task_id, run_id, event_id, proposal=False)


def _boundary_writer(outgoing: Delivery, task_id: str, run_id: str, cancel: threading.Event, failure: list[str]) -> Callable:
    def save(value: dict[str, Any], state: dict[str, Any]) -> None:
        if cancel.is_set():
            raise RuntimeError(failure[0])
        outgoing.record(task_id, run_id, {'operation': 'checkpoint', 'payload': value, 'evidence': []}, boundary=state)
    return save


def _fresh(tasks: Tasks, task: dict, run_id: str) -> dict[str, Any]:
    result = {'state': 'waiting_for_expiry', 'task': task['id'], 'run': run_id}
    if (task.get('lease') or {}).get('active'):
        return result
    try:
        tasks.recover_run(task['id'], run_id, 'The interrupted run has no matching completed checkpoint')
        result['state'] = 'fresh_attempt'
    except Error as error:
        result.update(state='recovery_blocked', reason=str(error))
    return result


def _orphaned(outgoing: Delivery, view: dict, seen: set[tuple[str, str]]) -> list[dict[str, Any]]:
    results = []
    local = view.get('local_device')
    if not isinstance(local, str) or not local:
        return results
    for task in view.get('tasks', []):
        lease = task.get('lease') or {}
        run_id = lease.get('id')
        key = (task['id'], run_id)
        if (task.get('state') != 'working' or task.get('worker') != outgoing.agent or not run_id
                or lease.get('execution_device') != local or key in seen
                or outgoing.outbox.outcome(outgoing.board, outgoing.agent, task['id'], run_id)):
            continue
        results.append(_fresh(outgoing.tasks, task, run_id))
    return results


def recover(s: Session, base: Path, prepare: Callable) -> list[dict[str, Any]]:
    """Replay saved events and prepare proposals from completed task turns."""
    outgoing = delivery(s, base)
    outgoing.flush()
    results = []
    view = outgoing.tasks.list()
    local = view.get('local_device')
    seen: set[tuple[str, str]] = set()
    for saved in outgoing.outbox.boundaries(s.board, s.name):
        task_id, run_id, state = saved['task'], saved['run'], saved['state']
        seen.add((task_id, run_id))
        disposition = outgoing.outbox.outcome(s.board, s.name, task_id, run_id)
        if disposition in ('pending', 'applied', 'duplicate'):
            continue
        task = outgoing.tasks.get(task_id)
        lease = task.get('lease') or {}
        if (task['state'] != 'working' or task.get('worker') != s.name or lease.get('id') != run_id
                or not local or lease.get('execution_device') != local):
            continue
        if disposition in ('stale', 'unverified'):
            results.append(_fresh(outgoing.tasks, task, run_id))
            continue
        scope = task.get('scope') or {}
        path = scope.get('project')
        project = Path(path).resolve() if isinstance(path, str) and path else None
        if state.get('phase') != 'turn_finished' or project is None or state.get('project') != str(project):
            results.append(_fresh(outgoing.tasks, task, run_id))
            continue
        try:
            proposal = prepare(task, project, state)
        except (OSError, RuntimeError, ValueError):
            results.append(_fresh(outgoing.tasks, task, run_id))
            continue
        event_id = _submission(outgoing, task, run_id, proposal)
        results.append(_result(outgoing, task_id, run_id, event_id, proposal=True))
    results.extend(_orphaned(outgoing, view, seen))
    return results


def execute(s: Session, base: Path, task_id: str, allocation_id: str, run: Callable, **options: Any) -> dict[str, Any]:
    """Claim one queued task, check out its worktree and persist its proposal or actionable blockage."""
    settings, tasks = Settings(**options), Tasks(s)
    task = tasks.get(task_id)
    if task['state'] != 'queued':
        raise ValueError('only a queued task may start')
    seconds = _wall(task, settings)
    run_id = tasks.claim(task_id, allocation_id)['id']
    outgoing = delivery(s, base)
    done, cancel = threading.Event(), threading.Event()
    deadline = time.monotonic() + seconds if seconds is not None else None
    failure: list[str] = []

    def supervise() -> None:
        next_heartbeat = time.monotonic()
        while not done.wait(0.05):
            if settings.stopped() or (deadline is not None and time.monotonic() >= deadline):
                failure.append('Worker stopped' if settings.stopped() else 'Task wall time limit reached')
                cancel.set()
                return
            if time.monotonic() >= next_heartbeat:
                try:
                    tasks.heartbeat(task_id, run_id)
                except OSError:
                    next_heartbeat = time.monotonic() + settings.heartbeat_s
                    continue
                except (Error, RuntimeError, ValueError) as error:
                    failure.append(f'Task lease heartbeat failed: {error}')
                    cancel.set()
                    return
                next_heartbeat = time.monotonic() + settings.heartbeat_s

    def checkpoint(value: dict[str, Any]) -> dict[str, Any]:
        if cancel.is_set():
            raise RuntimeError(failure[0])
        return _checkpoint(outgoing, task, run_id, value)

    boundary = _boundary_writer(outgoing, task_id, run_id, cancel, failure)

    watcher = threading.Thread(target=supervise, daemon=True)
    watcher.start()
    marker = worktree_lifecycle.assigned_file(base, s.name)
    try:
        scope = task_worktrees.activate(s, tasks.get(task_id))
        project = Path(scope['project']).resolve(strict=True)
        marker.write_text(str(project), encoding='utf-8')
        proposal = run(tasks.get(task_id), Run(project, cancel.is_set, checkpoint, boundary))
        if failure:
            raise RuntimeError(failure[0])
        event_id = _submission(outgoing, task, run_id, proposal)
        return _result(outgoing, task_id, run_id, event_id, proposal=True)
    except (Error, OSError, RuntimeError, ValueError) as error:
        reason = failure[0] if failure else str(error) or type(error).__name__
        return _blocked(outgoing, task_id, run_id, reason)
    finally:
        marker.unlink(missing_ok=True)
        done.set()
        watcher.join(timeout=1)
