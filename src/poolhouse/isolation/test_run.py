"""The tests a confined session asks for (a `test` frame of the session bridge), run by the launcher outside its box on a copy of its stage.

A box cannot nest a sandbox, bind a loopback port or reach the model server, which some tests need. The run is in a fresh copy of the stage (an
APFS clone on macOS), with the launcher's environment less every variable that names a secret; the exit status and the end of the output are
handed back. The project's own test isolation applies as for any run of ``scripts/test``.

What it reaches: the command and all it runs are the session's own code, run with no sandbox, so it reads and writes what this account does
(credentials among them), reaches the network and signals this account's processes: the reach of a delegate with no sandbox (docs/harnesses.md,
"A delegate"), for a session that edits. The copy keeps the run off the stage and its ``.git``. Nothing here waits for anyone.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from poolhouse import platform
from poolhouse.isolation.environment import TESTS as ENV

__all__ = ["ENV", "OUTPUT", "SECRET", "Runs", "command_of"]

OUTPUT = 64_000
"""The characters of a run's output that are handed back: its end, where every test runner prints its summary."""
MOST_WORDS, MOST_CHARS = 4096, 200_000
SECRET = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_KEY|_KEY$|^KEY$|AUTH|COOKIE|SESSION", re.IGNORECASE)
"""A variable of the launcher's environment whose name says it holds a secret, which a run never has."""
NOT_PASSED = (ENV, "POOLHOUSE_AGENT", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PYTEST_XDIST_TESTRUNUID")
"""What the launcher's own environment holds that would change a run: a box's marks and the variables of a pytest the launcher itself runs in."""
COPY = ["/bin/cp", "-cRp"] if sys.platform == "darwin" else ["/bin/cp", "-a", "--reflink=auto"]


def command_of(argv: object) -> list[str]:
    """``argv`` as a command to run: a non-empty list of texts with no NUL, of a bounded size. ValueError names what is wrong, never the text."""
    if not isinstance(argv, list) or not argv or not all(isinstance(each, str) for each in argv):
        raise ValueError("a test command is a list of words")
    if len(argv) > MOST_WORDS or sum(len(each) for each in argv) > MOST_CHARS or any("\0" in each for each in argv):
        raise ValueError("that test command is too long")
    return list(argv)


def _environment(copy: Path) -> dict[str, str]:
    """The launcher's environment for a run in ``copy``: no secret, no mark of a box, the copy's source first on ``PYTHONPATH`` and its own
    environment's programs first on ``PATH``."""
    out = {name: value for name, value in os.environ.items() if not SECRET.search(name) and name not in NOT_PASSED}
    programs = [str(copy / each / "bin") for each in (".venv", "venv") if (copy / each / "bin").is_dir()]
    out["PATH"] = os.pathsep.join([*programs, out.get("PATH", os.defpath)])
    out["PYTHONPATH"] = os.pathsep.join(each for each in (str(copy / "src"), out.get("PYTHONPATH", "")) if each)
    return out


class Runs:
    """The test runs of one session over ``stage``. Each run is in a copy of its own, kept until `stop` so that a job a run submitted to the
    test broker (``scripts/test submit``) still has its tree when the session waits for it."""

    def __init__(self, stage: str) -> None:
        self.stage = Path(stage)
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="poolhouse-tests-")))
        self._lock = threading.Lock()
        self._count = 0
        self._running: set[subprocess.Popen[bytes]] = set()

    def _copy(self) -> Path:
        with self._lock:
            self._count += 1
            copy = self.root / str(self._count)
        subprocess.run([*COPY, str(self.stage), str(copy)], check=True, capture_output=True, timeout=600)
        return copy

    def __call__(self, argv: Sequence[str]) -> Mapping[str, Any]:
        """Run ``argv`` in a fresh copy of the stage: its exit status, the end of what it printed, and whether that end is all of it."""
        words = command_of(list(argv))
        copy = self._copy()
        with tempfile.TemporaryFile() as out:
            process = platform.start_process(words, cwd=copy, env=_environment(copy), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            with self._lock:
                self._running.add(process)
            try:
                status = process.wait()
            finally:
                with self._lock:
                    self._running.discard(process)
            size = out.tell()
            out.seek(max(size - OUTPUT * 4, 0))
            text = out.read().decode("utf-8", errors="replace")
        return {"exit": status, "output": text[-OUTPUT:], "whole": size <= OUTPUT and len(text) <= OUTPUT}

    def stop(self) -> None:
        """End every run still going and remove the copies: the launch's services stop so when it ends."""
        with self._lock:
            running = list(self._running)
        for process in running:
            with contextlib.suppress(OSError):
                platform.terminate_process_group(process, force=True)
        shutil.rmtree(self.root, ignore_errors=True)
