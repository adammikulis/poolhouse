"""The daemon's jobs are jobs of the one store: a `poolhouse.jobs.Job` and its runs, read back with `poolhouse.jobs` -- real children, in ``tmp_path``."""

import json
import sys
import time

import pytest

from poolhouse import jobs
from poolhouse.fleet.jobs import JobRunner, Live


def wait_for(check, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.02)
    pytest.fail('the job did not reach the expected state')


def test_a_submitted_job_is_a_job_of_the_store_and_its_launch_is_a_run(tmp_path):
    runner = JobRunner(tmp_path / 'runner')
    try:
        live = runner.submit('say hi', [sys.executable, '-c', 'print("hi")'], str(tmp_path), {'WHO': 'me'}, by='member-1')
        store = runner.job_dir(live.id).parent
        wait_for(lambda: live.state == 'done' and (ran := jobs.latest(jobs.load(live.id, home=store))) is not None and ran.outcome == 'done')
        stored = jobs.load(live.id, home=store)
        assert (stored.kind, stored.name, stored.cwd, stored.env, stored.requester) == ('command', 'say hi', str(tmp_path), {'WHO': 'me'}, 'member-1')
        assert stored.argv == tuple(live.argv) and not stored.confined
        (run,) = jobs.runs(stored)
        assert (run.number, run.outcome, run.returncode, run.phase) == (1, 'done', 0, '')
        assert run.pid == live.pid and run.process_started == live.process_started and run.ended
        assert jobs.standing(stored) == 'done'
        assert [each.id for each in jobs.listed(home=runner.job_dir(live.id).parent)] == [live.id], 'one job, whatever its runs'
    finally:
        runner.shutdown()


def test_a_job_put_back_in_the_queue_has_a_second_run_and_is_not_a_second_job(tmp_path):
    release = tmp_path / 'release'
    code = f"import pathlib, time\nwhile not pathlib.Path({str(release)!r}).exists(): time.sleep(0.02)"
    open_ = {'now': True}
    runner = JobRunner(tmp_path / 'runner', gate=lambda: (open_['now'], 'held'))
    try:
        live = runner.submit('waits', [sys.executable, '-c', code], str(tmp_path))
        wait_for(lambda: live.state == 'running')
        open_['now'] = False
        assert runner.stop_running(grace_s=5) == [live.id]
        assert live.state == 'queued' and live.pid is None
        stopped = jobs.latest(jobs.load(live.id, home=runner.job_dir(live.id).parent))
        assert (stopped.number, stopped.outcome, stopped.reason) == (1, 'stopped', 'requeued: stopped so that the daemon could restart, and it waits for a slot again')
        release.touch()
        open_['now'] = True
        runner._wake.set()
        store = runner.job_dir(live.id).parent
        wait_for(lambda: [each.outcome for each in jobs.runs(jobs.load(live.id, home=store))] == ['stopped', 'done'])
        assert [each.number for each in jobs.runs(jobs.load(live.id, home=store))] == [1, 2]
    finally:
        release.touch()
        runner.shutdown()


def test_what_clients_see_of_a_job_is_the_view_they_always_had(tmp_path):
    runner = JobRunner(tmp_path / 'runner', gate=lambda: (False, 'Held'))
    try:
        live = runner.submit('queued', [sys.executable, '-c', 'pass'], str(tmp_path), by='member-1')
        assert set(live.public()) == {'id', 'name', 'argv', 'cwd', 'state', 'pid', 'process_started', 'recovery_note', 'capacity_held',
                                      'returncode', 'submitted_at', 'started_at', 'finished_at', 'env', 'log', 'by', 'confined'}
        assert live.public()['state'] == 'queued' and live.public()['by'] == 'member-1' and live.public()['submitted_at'] > 0
        live.state = 'launching'
        assert live.public()['state'] == 'queued', 'a launch in progress still waits from where they stand'
        live.state = 'running'
        live.pid, live.started_at = 4242, time.time() - 3
        assert live.public()['state'] == 'running' and live.public()['elapsed_s'] >= 3
    finally:
        runner.shutdown()


def test_a_job_that_broke_is_a_failed_run_whose_reason_says_so(tmp_path):
    runner = JobRunner(tmp_path / 'runner', gate=lambda: (False, 'Held'))
    runner.record(Live('stale', 'Stale', [sys.executable, '-c', 'pass'], str(tmp_path), state='launching'))
    runner.shutdown()
    restored = JobRunner(tmp_path / 'runner')
    try:
        live = restored.jobs['stale']
        assert live.broke and live.state == 'failed' and live.recovery_note == 'The prior execution outcome is unknown; the job was not replayed.'
        run = jobs.latest(jobs.load('stale', home=restored.job_dir('stale').parent))
        assert run.outcome == 'failed' and run.reason == 'interruption: ' + live.recovery_note and run.capacity_held
        written = json.loads((restored.job_dir('stale') / 'runs' / '1.json').read_text())
        assert written['outcome'] == 'failed' and 'state' not in written, 'a state is read off the run, never kept beside it'
    finally:
        restored.shutdown()
