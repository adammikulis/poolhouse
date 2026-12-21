"""A node inside an app bundle is its own responsible program on macOS, whatever started it (`own.rs`).

The real node binary in a throwaway bundle, started from this process: a temporary state directory, loopback only, so no
permission is asked for. Elsewhere there is no such thing, and the node keeps the directory it was started in.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
from node_kit import node_binary  # noqa: F401 (fixture)

from poolhouse import node_health, node_permission


def test_a_bundled_node_is_responsible_for_itself_and_leaves_its_starting_directory(node_binary, tmp_path):  # noqa: F811
    macos = sys.platform == "darwin"
    executable = tmp_path / "Throwaway.app" / "Contents" / "MacOS" / "poolhouse-node"
    executable.parent.mkdir(parents=True)
    shutil.copy2(node_binary, executable)
    project = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    state = Path(tempfile.mkdtemp(prefix="own"))
    proc = subprocess.Popen([str(executable), "run", "--state", str(state), "--listen", "127.0.0.1:0", "--beacon-bind", "127.0.0.1:0"],
                            cwd=project, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while (said := node_health.node_health(state)) is None and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert said is not None and said["pid"] == proc.pid, "the node answers as the process that was started"
        running = psutil.Process(proc.pid)
        assert Path(running.cwd()).resolve() == (state if macos else project).resolve()
        if macos:
            assert Path(node_permission.responsible_path(proc.pid)).resolve() == executable.resolve()
            assert Path(node_permission.responsible_path(os.getpid())).resolve() != executable.resolve()
            assert "--project-key" in running.cmdline()
    finally:
        proc.kill()
        proc.wait(timeout=30)
        shutil.rmtree(state, ignore_errors=True)
