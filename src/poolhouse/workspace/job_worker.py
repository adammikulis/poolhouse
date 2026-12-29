"""Local coding workers consume task assignments on the board and preserve blocked outcomes."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from poolhouse.board.client import NodeError
from poolhouse.board.jobs import Jobs
from poolhouse.board.session import Session
from poolhouse.errors import Denied
from poolhouse.workspace import job_coding, job_runtime, localagent as la, localloop, localslot
from poolhouse.workspace.job_scheduler import execution_config

__all__ = ["assigned", "run"]


def assigned(s: Session, runner: la.Agent) -> dict[str, Any] | None:
    """The oldest queued task assigned to this worker on the model it runs, with its allocation, or None."""
    found, model = [], localslot.model_of(runner)
    for task in Jobs(s).list()['jobs']:
        if task['state'] != 'queued':
            continue
        for assignment in reversed(task['assignments']):
            if assignment['worker'] == runner.identity and assignment['model'] == model:
                found.append({'job': task['id'], 'allocation_id': assignment['id'], 'created_at': task['created_at'],
                              'allocations': task['allocations']})
                break
    return min(found, key=lambda row: row['created_at'], default=None)


def _verified(runner: la.Agent, allocation: dict[str, Any]) -> None:
    """Refuse an allocation made for another configuration of the worker than the one it runs with now."""
    made = next((row for row in allocation['allocations'] if row['id'] == allocation['allocation_id']), None)
    if made is None or made.get('execution_config') != execution_config(runner):
        raise Denied('the worker execution configuration changed after allocation')


def run(base: Path, name: str) -> None:
    """Execute assigned jobs until the worker's maintained stop flag is set. A slot of the model is held only while a job runs."""
    status = la.Status(base, name)
    held = None
    try:
        while not la.stop_file(base, name).exists():
            if la.pause_file(base, name).exists():
                status.update(state='paused', detail='Project jobs wait until resumed')
                time.sleep(1)
                continue
            agent = la.load(base, name)
            if agent is None:
                raise ValueError('the registered local worker is missing')
            if agent.harness not in ('pi', 'claude'):
                raise ValueError('project task work needs a supported coding harness')
            s = la.session_of(agent)
            if held is None:
                held = localloop.lease_model(agent)
                status.update(lease=held.lease)
            allocation = assigned(s, agent)
            if not allocation:
                status.update(state='idle', detail='Waiting for a task assignment')
                time.sleep(1)
                continue
            _verified(agent, allocation)
            slot = localslot.acquire(s, agent)
            if slot is None:
                status.update(state='waiting', detail=f'Waiting for a free slot of {localslot.model_of(agent)}', task=allocation['job'])
                time.sleep(1)
                continue
            status.update(state='working', detail='Executing project task', task=allocation['job'], slot=slot)

            def native(task, project, stopped, checkpoint, bound=(agent, s)):
                runner, board = bound
                return job_coding.perform(board, base, runner, task, job_coding.Run(project, stopped, checkpoint))

            with localslot.kept(s, slot):
                outcome = job_runtime.execute(s, base, allocation['job'], allocation['allocation_id'], native,
                                               stopped=lambda: la.stop_file(base, name).exists(),
                                               wall_s=localloop.caps_of(agent).seconds)
            status.update(state=outcome.get('state', 'review'), detail=outcome.get('blocked_reason', 'Awaiting independent review'),
                          task=allocation['job'], slot='')
    finally:
        status.update(state='stopped', detail='Project worker stopped')
        try:
            if held is not None:
                held.release()
        except (NodeError, OSError, RuntimeError) as error:
            status.update(detail=f'Project worker stopped; lease cleanup failed: {error}')
            raise
        status.update(lease={}, slot='')
