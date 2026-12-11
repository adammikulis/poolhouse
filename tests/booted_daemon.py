"""A real ``poolhouse-traind`` of a test's own state folder on a loopback port, ended with the block."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from poolhouse.fleet.launch import already_running

SOURCE = Path(__file__).resolve().parent.parent / "src"


@dataclass(frozen=True, slots=True)
class Booted:
    process: subprocess.Popen
    port: int


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def booted_daemon(root: Path, *, port: int = 0):
    """The daemon of ``root`` answering ``/health``; started on ``port``, else a free one."""
    port = port or _free_port()
    log = root.parent / f"traind-{port}.out"
    with log.open("ab") as out:
        process = subprocess.Popen(
            [sys.executable, "-m", "poolhouse.cli.daemon", "--root", str(root), "--host", "127.0.0.1",
             "--port", str(port), "--no-web"],
            env={**os.environ, "PYTHONPATH": str(SOURCE), "PYTHONUNBUFFERED": "1"}, stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while already_running(port) is None:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"the daemon never answered /health:\n{log.read_text(errors='replace')[-4000:]}")
                time.sleep(0.1)
            yield Booted(process, port)
        finally:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
