"""Cancelling a test run stops only its own native build processes."""

import os
import subprocess
import sys
import time

import affected
import gatescope
import psutil
import pytest
import testapp
import testhistory
import testnode
import testreuse_key
import testreuse_run
import testslots


@pytest.mark.parametrize('operation', ['fetch', 'compile', 'app', 'version'])
def test_cancellation_stops_a_build_tree_without_signalling_a_bystander(tmp_path, operation):
    marker = tmp_path / 'child.pid'
    target = tmp_path / 'target'
    (target / 'debug').mkdir(parents=True)
    program = (
        "import os,pathlib,subprocess,sys,time\n"
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)'])\n"
        "pathlib.Path(os.environ['BUILD_CHILD']).write_text(str(child.pid))\n"
        "time.sleep(1)\n"
        "child.terminate(); child.wait()\n"
        "pathlib.Path(os.environ['BUILD_BINARY']).write_text('built')\n"
        "print('rustc 1.99.0')\n"
    )
    for name in ('fetch', 'build', 'probe'):
        (tmp_path / name).write_text(program)
    environment = {**os.environ, 'BUILD_CHILD': str(marker), 'BUILD_BINARY': str(target / 'debug' / testnode.node_binary.name())}
    bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    token = testslots.CHECK_CANCELLED.set(lambda: (_ for _ in ()).throw(KeyboardInterrupt()) if marker.is_file() else None)
    try:
        with pytest.raises(KeyboardInterrupt):
            if operation == 'fetch':
                testnode.fetch(sys.executable, tmp_path, environment)
            elif operation == 'compile':
                from unittest.mock import patch
                with patch.object(testnode, 'account_environment', return_value=environment):
                    testnode.compile_node(tmp_path, target, sys.executable, 1)
            elif operation == 'app':
                testapp.run([sys.executable, str(tmp_path / 'probe')], tmp_path, environment)
            else:
                from unittest.mock import patch
                with patch.object(testnode, 'account_environment', return_value=environment):
                    testnode.version('rustc', sys.executable, [str(tmp_path / 'probe')])
        pid = int(marker.read_text())

        def alive():
            try:
                child = psutil.Process(pid)
                return child.is_running() and child.status() != psutil.STATUS_ZOMBIE
            except psutil.NoSuchProcess:
                return False

        deadline = time.monotonic() + 5
        while alive() and time.monotonic() < deadline:
            time.sleep(.01)
        assert not alive()
        assert bystander.poll() is None
    finally:
        testslots.CHECK_CANCELLED.reset(token)
        bystander.terminate()
        bystander.wait()


@pytest.mark.parametrize('operation', ['head', 'interpreter'])
def test_reuse_probes_observe_cancellation(tmp_path, operation):
    def cancel():
        raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            if operation == 'head':
                testreuse_run.head(tmp_path)
            else:
                testreuse_key._executed.clear()
                testreuse_key.executed_identity([sys.executable])
    finally:
        testslots.CHECK_CANCELLED.reset(token)


@pytest.mark.parametrize('operation', ['affected', 'gate-scope', 'history'])
def test_preflight_git_probes_observe_cancellation(tmp_path, operation):
    def cancel():
        raise KeyboardInterrupt

    token = testslots.CHECK_CANCELLED.set(cancel)
    try:
        with pytest.raises(KeyboardInterrupt):
            if operation == 'affected':
                affected.memo_path(tmp_path)
            elif operation == 'gate-scope':
                gatescope.base_ref(tmp_path, '0.3dev')
            else:
                testhistory.history_path(tmp_path)
    finally:
        testslots.CHECK_CANCELLED.reset(token)
