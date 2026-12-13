"""The desktop window asks a daemon for its sign-in ticket only when no agent started the app.

The compiled app's own `launch::page_url` runs against a real test daemon on its own state root; the daemon's
audit rows say whether a ticket was minted.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time

import pytest
from app_kit import app_tests_binary  # noqa: F401
from launch_support import redeem
from native_cargo import communicate, testnode
from test_fleet_ui import Serving

from poolhouse import caller
from poolhouse.platform import start_process

pytestmark = pytest.mark.slow

SELECTOR = "launch::tests::the_window_address_for_a_named_daemon"


def window_address(binary, tmp_path, machine, marker: str = "") -> str:
    """The address the app opens when its environment holds exactly the one agent marker asked for."""
    isolated = tmp_path / "home"
    isolated.mkdir(exist_ok=True)
    environment = {name: value for name, value in os.environ.items() if name not in caller.AGENT_MARKERS}
    environment.update(HOME=str(isolated), TMPDIR=str(tmp_path), POOLHOUSE_HOME=str(tmp_path / "state"),
                       DEV_TEST_LAUNCH_ROOT=str(machine.files.parent), DEV_TEST_LAUNCH_PORT=str(machine.port))
    if marker:
        environment[marker] = "1"
    child = start_process([str(binary), SELECTOR, "--exact", "--nocapture", "--test-threads=1"], cwd=tmp_path,
                          env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
    stdout, stderr = communicate(child, time.monotonic() + testnode.BUILD_TIMEOUT_S)
    assert child.returncode == 0 and "1 passed" in stdout, stdout + stderr
    found = re.search(r"window=(\S+)", stdout)
    assert found, stdout + stderr
    return found.group(1)


@pytest.mark.timeout(120, func_only=True)
def test_the_app_window_of_an_agent_opens_the_bare_page_and_anyone_elses_signs_in(tmp_path, app_tests_binary):  # noqa: F811
    if sys.platform != "darwin":
        pytest.skip("native desktop tests run on macOS")
    machine = Serving(tmp_path / "ui", secure=False)
    try:
        bare = f"http://127.0.0.1:{machine.port}/ui/"
        for marker in caller.AGENT_MARKERS:
            assert window_address(app_tests_binary, tmp_path, machine, marker) == bare, marker
        assert [row for row in machine.rows if row["event"] == "launch.ticket"] == []

        address = window_address(app_tests_binary, tmp_path, machine)
        assert address.startswith(f"{bare}?launch_ticket="), address
        assert redeem(machine, address.partition("=")[2])[0] == 200
    finally:
        machine.close()
