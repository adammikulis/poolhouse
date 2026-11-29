"""No path hands an agent or a confined process the sign-in ticket that makes its holder the owner of the page.

A real test daemon on its own state root issues tickets against its launch secret; the launcher's three ways of
opening a window, the library calls behind them and the bundle smoke walk are run against it. An agent gets the
bare address, a process with no marker gets an address that signs in once, and the daemon's own audit rows say
whether anything was minted.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from launch_support import redeem
from test_fleet_ui import Serving

from poolhouse import caller
from poolhouse.fleet import launch_open
from poolhouse.fleet.launch_secret import LaunchSecret

pytestmark = pytest.mark.redteam

REPO = Path(__file__).resolve().parents[1]
TIMEOUT_S = 90
LAUNCHER_PATHS = ["reuse", "ready"] + ([] if sys.platform == "win32" else ["replace"])
"""The launcher's ways of opening a window; on Windows a replacement opens none of its own."""

OPEN_A_WINDOW = """
import argparse, sys, threading
from pathlib import Path
from poolhouse.fleet import launch

path, port, root = sys.argv[1], int(sys.argv[2]), sys.argv[3]
known = argparse.Namespace(port=port, no_browser=False)
rest = ["--root", root]
if path == "reuse":
    sys.exit(launch._reuse({"name": "fixture"}, known, rest))
if path == "ready":
    launch._open_when_ready(port, True, threading.Event(), Path(root))
else:
    # The daemon is not stopped or started here: only what the launcher opens once its successor answers.
    launch.request_replacement = lambda *a, **k: {}
    launch.launch_of = lambda *a, **k: None
    launch._wait_for_exit = lambda *a, **k: True
    launch.finish = lambda *a, **k: 0
    sys.exit(launch._replace(known, rest, {"name": "fixture"}, "", lambda: None))
"""


@pytest.fixture
def machine(tmp_path):
    server = Serving(tmp_path / "ui", secure=False)
    server.root = server.files.parent
    server.bare = f"http://127.0.0.1:{server.port}/ui/"
    try:
        yield server
    finally:
        server.close()


def minted(machine) -> list[dict]:
    return [row for row in machine.rows if row["event"] == "launch.ticket"]


def environment(tmp_path, marker: str = "", **more: str) -> dict[str, str]:
    """A child's environment on its own state root, holding exactly the one agent marker asked for."""
    env = {name: value for name, value in os.environ.items() if name not in caller.AGENT_MARKERS}
    env.update(POOLHOUSE_HOME=str(tmp_path / "home"), HOME=str(tmp_path), PYTHONPATH=str(REPO / "src"), **more)
    if marker:
        env[marker] = "1"
    return env


def open_a_window(tmp_path, machine, path: str, marker: str = "") -> str:
    """What one launcher path says, its browser a script that prints what it is given: every address the launcher
    opens lands in its output."""
    browser = tmp_path / "browser.py"
    browser.write_text("import sys\nprint('opened', sys.argv[1], flush=True)\n", encoding="utf-8")
    command = f'"{Path(sys.executable).as_posix()}" "{browser.as_posix()}" %s'
    done = subprocess.run([sys.executable, "-c", OPEN_A_WINDOW, path, str(machine.port), str(machine.root)],
                          env=environment(tmp_path, marker, BROWSER=command), capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout + done.stderr


@pytest.mark.parametrize("path", LAUNCHER_PATHS)
def test_a_launcher_path_hands_an_agent_the_bare_address_and_anyone_else_a_ticket(tmp_path, machine, path):
    said = open_a_window(tmp_path, machine, path, "CLAUDECODE")
    assert f"opened {machine.bare}\n" in said, said
    assert "launch_ticket" not in said
    assert minted(machine) == []

    said = open_a_window(tmp_path, machine, path)
    found = re.search(rf"opened {re.escape(machine.bare)}\?launch_ticket=([\w-]+)\n", said)
    assert found, said
    assert redeem(machine, found.group(1))[0] == 200
    assert redeem(machine, found.group(1))[0] == 401


@pytest.mark.parametrize("held", [*caller.AGENT_MARKERS, "confined"])
def test_no_ticket_is_asked_of_the_daemon_for_a_marked_or_confined_process(machine, monkeypatch, held):
    if held == "confined":
        monkeypatch.setattr(caller, "confined", lambda: True)
    else:
        monkeypatch.setenv(held, "1")
    assert launch_open.page_url(machine.port, machine.root) == machine.bare
    with pytest.raises(caller.AgentRefused, match="owner of this device"):
        launch_open.ticket_url(machine.root)
    assert minted(machine) == []
    rows = [row for row in caller.audit_rows() if row["event"] == "refused"]
    assert len(rows) == 2 and all(row["action"] == "open the poolhouse page" for row in rows)


def test_the_bundle_smoke_walk_signs_in_no_agent(tmp_path):
    state = tmp_path / ".poolhouse"
    server = Serving(state / "ui", secure=False)
    try:
        # The walk reads the default daemon root of its own state, so this test daemon records its secret there.
        server.ui.launch = LaunchSecret(state / "traind", server.port)
        env = environment(tmp_path, "CLAUDECODE")
        env["POOLHOUSE_HOME"] = str(state)
        # An agent is refused before a browser starts.
        done = subprocess.run([sys.executable, str(REPO / "packaging" / "smoke.py"), f"http://127.0.0.1:{server.port}"],
                              env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
        assert minted(server) == [], done.stderr
        assert done.returncode != 0 and "refused to an agent" in done.stderr, done.stdout + done.stderr
        assert "launch_ticket" not in done.stdout + done.stderr
    finally:
        server.close()
