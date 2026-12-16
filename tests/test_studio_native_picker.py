"""Compile the actual app and exercise its isolated native picker and origin tests."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
from app_kit import app_tests_binary  # noqa: F401
from native_cargo import ACCOUNT, communicate, testnode

from poolhouse.platform import start_process

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.timeout(120, func_only=True)
def test_native_picker_and_app_capabilities(tmp_path, app_tests_binary):  # noqa: F811
    temporary = tmp_path / 'temporary'
    temporary.mkdir()
    isolated = tmp_path / 'home'
    isolated.mkdir()
    environment = {**os.environ, 'HOME': str(isolated), 'TMPDIR': str(temporary),
                   'RUSTUP_HOME': str(ACCOUNT / '.rustup'), 'CARGO_HOME': str(ACCOUNT / '.cargo'),
                   'POOLHOUSE_HOME': str(tmp_path / 'state')}
    binary = app_tests_binary
    assert binary.is_file() and not binary.is_symlink()
    argv = [str(binary), '--test-threads=1']
    process = start_process(argv, cwd=tmp_path, env=environment, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stdout, stderr = communicate(process, time.monotonic() + testnode.BUILD_TIMEOUT_S)
    assert process.returncode == 0, stdout + stderr
    assert 'test result: ok.' in stdout and '0 failed;' in stdout, stdout + stderr
    assert 'studio_watch::tests::only_daemon_mode_and_actual_os_selection_reach_private_completion ... ok' in stdout
    assert 'coding_project::tests::folder_selection_is_private_and_returns_only_opaque_project ... ok' in stdout
    assert 'coding_project::tests::late_completion_rejection_is_never_retried_or_rebound ... ok' in stdout
    assert 'security_tests::capabilities_reject_remote_shell_and_foreign_windows ... ok' in stdout
