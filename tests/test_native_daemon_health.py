"""The window knows its own daemon on every computer, a slow one included.

Runs the compiled app's own `daemon::tests` in isolated state.
"""
from __future__ import annotations

import os
import subprocess
import time

import pytest
from app_kit import app_tests_binary  # noqa: F401
from native_cargo import communicate, testnode

from poolhouse.platform import start_process


@pytest.mark.timeout(120, func_only=True)
def test_the_window_waits_for_a_daemon_slow_to_answer_its_first_health_request(tmp_path, app_tests_binary):  # noqa: F811
    isolated = tmp_path / "home"
    isolated.mkdir()
    environment = {**os.environ, "HOME": str(isolated), "TMPDIR": str(tmp_path), "TEMP": str(tmp_path),
                   "TMP": str(tmp_path), "POOLHOUSE_HOME": str(tmp_path / "state")}
    child = start_process([str(app_tests_binary), "daemon::tests", "--test-threads=1"], cwd=tmp_path, env=environment,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stdout, stderr = communicate(child, time.monotonic() + testnode.BUILD_TIMEOUT_S)
    assert "daemon::tests::a_daemon_slow_to_answer_its_first_health_request_is_still_ours ... ok" in stdout, stdout + stderr
    assert child.returncode == 0, stdout + stderr
