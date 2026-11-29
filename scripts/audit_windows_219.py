"""Temporary hosted audit; each test tree is contained by a parent job."""
import os
import subprocess
import sys
from pathlib import Path

root = Path.cwd()
sys.path.insert(0, str(root / 'src'))
from poolhouse import owned_windows

cases = [
 ('test_a_supervisor_finishing_after_releasing_its_lock_is_not_reported_as_leaked', 'tests/daemon_guard.py', 'deadline = time.monotonic() + node_launch.STOP_WAIT_S', 'deadline = time.monotonic() - 1'),
 ('test_native_job_ends_its_child_when_the_owner_crashes', 'src/poolhouse/owned_windows.py', 'LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE', 'LimitFlags = 0  # mutation'),
 ('test_native_launch_preserves_streams_arguments_environment_and_cwd[True]', 'src/poolhouse/owned_winlaunch.py', '        entries[key.upper()] = (key, value)', '        if key.upper() != "OWNED_TEST": entries[key.upper()] = (key, value)'),
 ('test_native_launch_preserves_streams_arguments_environment_and_cwd[False]', 'src/poolhouse/owned_winlaunch.py', '        entries[key.upper()] = (key, value)', '        if key.upper() != "OWNED_TEST": entries[key.upper()] = (key, value)'),
 ('test_windows_job_ends_descendants_and_leaves_an_unrelated_process', 'src/poolhouse/owned_windows.py', '    def kill(self):\n        self.terminate()', '    def kill(self):\n        pass'),
 ('test_closing_a_completed_job_stops_its_lingering_descendant', 'src/poolhouse/owned_windows.py', '    def close(self):\n        if self._handle is not None:', '    def close(self):\n        return\n        if self._handle is not None:'),
]
env = dict(os.environ, PYTHONPATH=str(root / 'src'), PYTHONDONTWRITEBYTECODE='1')
for index, (test, filename, old, new) in enumerate(cases):
    path = root / filename
    original = path.read_text(encoding='utf-8')
    assert original.count(old) == 1, test
    try:
        for mode in ('baseline', 'mutant'):
            path.write_text(original if mode == 'baseline' else original.replace(old, new), encoding='utf-8')
            base = Path(os.environ['RUNNER_TEMP']) / f'p219-{index}-{mode}'
            log = Path(os.environ['RUNNER_TEMP']) / f'p219-{index}-{mode}.log'
            cmd = [sys.executable, '-m', 'pytest', f'tests/test_owned_windows.py::{test}', '-q', '-n', '0', '-p', 'no:cacheprovider', '--tb=short', f'--basetemp={base}']
            with log.open('w+b') as out:
                owner = owned_windows.start(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
                try:
                    code = owner.wait(timeout=90)
                finally:
                    owner.cancel()
            output = log.read_text(encoding='utf-8', errors='replace')
            print(f'CASE {test} {mode} exit={code}\n{output}', flush=True)
            if mode == 'baseline':
                assert code == 0 and '1 passed' in output, test
            else:
                assert code != 0 and f'FAILED tests/test_owned_windows.py::{test}' in output, test
                assert 'ERROR at setup' not in output and 'ERROR collecting' not in output, test
    finally:
        path.write_text(original, encoding='utf-8')
