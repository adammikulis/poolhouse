"""A setup is a job of kind `setup` in a store of its own: its state is its run's, and its stages are its run's steps."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

from poolhouse import jobs as runner, procscan
from poolhouse.fleet import setup_queue


def request(key='a' * 32):
    return {'idempotency_key': key, 'binding': {'scope': 'one', 'device': 'device'},
            'selection': {'model_id': 'model', 'download': False}}


def finished(jobs, ident):
    until = time.monotonic() + 5
    while time.monotonic() < until:
        row = jobs.get(ident)
        if row['state'] not in setup_queue.ACTIVE:
            return row
        time.sleep(.01)
    raise AssertionError(jobs.get(ident))


def stored(tmp_path, ident):
    job = runner.load(ident, home=tmp_path / 'setup')
    return job, runner.runs(job)


def test_a_preparation_is_a_job_of_kind_setup_whose_stages_are_the_steps_of_its_run(tmp_path):
    jobs = setup_queue.Jobs(tmp_path)

    def operation(progress):
        for stage in ('runtime', 'transfer', 'verify'):
            progress.stage(stage, done=1, total=2)
        return {'ok': True}

    row = jobs.prepare(request(), operation, current=lambda: True)
    assert finished(jobs, row['id'])['state'] == 'done'
    job, runs = stored(tmp_path, row['id'])
    assert (job.kind, job.name) == ('setup', setup_queue.PREPARATION)
    assert [(run.number, run.outcome) for run in runs] == [(1, 'done')]
    assert [(step.name, step.outcome) for step in runs[0].steps] == [('runtime', 'done'), ('transfer', 'done'), ('verify', 'done')]
    assert jobs.get(row['id'])['stage'] == 'verify'


def test_an_installation_that_failed_and_one_that_was_cancelled_are_runs_that_ended_so(tmp_path):
    jobs = setup_queue.Jobs(tmp_path)
    failed = jobs.start('libraries', {'install': ['core']}, lambda progress: {'changed': {'core': {'ok': False, 'error': 'offline'}}})
    assert finished(jobs, failed['id'])['error'] == 'offline'
    job, runs = stored(tmp_path, failed['id'])
    assert (job.kind, job.name, runs[0].outcome, runs[0].reason) == ('setup', 'libraries', 'failed', '')

    stopped = jobs.start('server', {'x': 1}, None)
    assert jobs.get(stopped['id'])['state'] == 'waiting'
    jobs._update(stopped, state='stopped')
    assert stored(tmp_path, stopped['id'])[1][0].outcome == 'stopped'
    assert jobs.get(stopped['id'])['state'] == 'stopped'


def test_an_abandoned_setup_is_a_failed_run_with_an_interruption_and_reads_back_as_broken_off(tmp_path, monkeypatch):
    jobs = setup_queue.Jobs(tmp_path)
    row = jobs.prepare(request(), lambda progress: {}, current=lambda: True)
    finished(jobs, row['id'])
    jobs._save({**jobs.get(row['id']), 'state': 'installing', 'stage': 'probe', 'pid': 987654, 'born': 0})
    monkeypatch.setattr(procscan, 'alive', lambda pid: False)
    reopened = setup_queue.Jobs(tmp_path)
    assert reopened.get(row['id'])['state'] == 'failed' and reopened.get(row['id'])['broke'] is True
    run = stored(tmp_path, row['id'])[1][0]
    assert run.outcome == 'failed' and run.reason.startswith('interruption: ')
    assert all(step.outcome == 'failed' for step in run.steps if step.name == 'probe')


def test_a_setup_that_is_waiting_or_going_is_an_open_run_that_names_its_process(tmp_path):
    jobs = setup_queue.Jobs(tmp_path)
    waiting = jobs.start('server', {'x': 1}, None)
    run = stored(tmp_path, waiting['id'])[1][0]
    assert (run.outcome, run.phase, run.pid) == ('', 'waiting', waiting['pid'])
    jobs._update(waiting, state='installing')
    assert stored(tmp_path, waiting['id'])[1][0].phase == ''
    with pytest.raises(ValueError, match='not a state of a setup'):
        jobs._update(waiting, state='running')


KILLED = """
import os, sys
from poolhouse import jobs as runner
from poolhouse.fleet import setup_queue

jobs = setup_queue.Jobs(sys.argv[1])
row = jobs.start('libraries', {'install': ['core']}, None)
jobs._update(row, state='installing')
real = runner.write_run

def write(run):
    if run.outcome:
        os._exit(9)   # the process is killed between the two writes of the ending
    return real(run)

runner.write_run = write
jobs._update(row, state='done', note='Installation complete', result={'changed': {'core': {'ok': True}}})
"""


def test_a_process_killed_between_the_two_writes_of_an_ending_loses_neither_its_result_nor_its_state(tmp_path):
    src = Path(__file__).resolve().parents[1] / 'src'
    killed = subprocess.run([sys.executable, '-c', KILLED, str(tmp_path)], env={**__import__('os').environ, 'PYTHONPATH': str(src)}, check=False)
    assert killed.returncode == 9
    [row] = setup_queue.Jobs(tmp_path).all()
    assert row['result'] == {'changed': {'core': {'ok': True}}}, 'the result was written before the run ended'
    assert row['state'] == 'failed' and 'broke off' in row['error'], 'a setup whose process is gone and whose run never ended is reported for retry'
