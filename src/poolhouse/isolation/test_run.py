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
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from poolhouse import home as state_home, platform
from poolhouse.isolation.environment import TESTS as ENV

__all__ = ["ENV", "OUTPUT", "SECRET", "Runs", "command_of"]

OUTPUT = 64_000
"""The characters of a run's output that are handed back: its end, where every test runner prints its summary."""
MOST_WORDS, MOST_CHARS = 4096, 200_000
SECRET = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_KEY|_KEY$|^KEY$|AUTH|COOKIE|SESSION|_SOCK$|GPG_|AGENT_INFO", re.IGNORECASE)
"""A variable of the launcher's environment whose name says it holds a secret or reaches one (an SSH or GPG agent's socket), which a run never
has."""
MOST_SECONDS = 4 * 3600.0
"""The longest a run goes on, past which it is ended with everything it started: longer than a whole tier set takes on this computer."""
NOT_PASSED = (ENV, "POOLHOUSE_AGENT", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PYTEST_XDIST_TESTRUNUID")
"""What the launcher's own environment holds that would change a run: a box's marks and the variables of a pytest the launcher itself runs in."""
JOB_QUERIES = ("wait", "result", "status", "cancel", "subscribe")
"""The `scripts/test` commands that ask about a job by its id."""
JOB = re.compile(r"^(\d{8}-\d{6}-[0-9a-f]{4})$", re.MULTILINE)
"""The id `scripts/test submit` prints on a line of its own."""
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
    programs = [os.path.realpath(copy / each / "bin") for each in (".venv", "venv") if (copy / each / "bin").is_dir()]   # a linked one's own path
    out["PATH"] = os.pathsep.join([*programs, out.get("PATH", os.defpath)])
    out["PYTHONPATH"] = os.pathsep.join(each for each in (str(copy / "src"), out.get("PYTHONPATH", "")) if each)
    return out


def _given_back(copy: Path) -> None:
    """Write into ``copy`` the committed files a stage is not given (`history.give` marks them skip-worktree: a credential's name, a control
    name), as its own index holds them, so a test that reads one (a contract schema named for credentials) finds it. They are in the stage's
    ``.git``, which the box reads, so nothing the session could not read is added; a file the session deleted is not marked and stays gone."""
    if not (copy / ".git").exists():
        return
    listed = subprocess.run(["git", "-C", str(copy), "ls-files", "-z", "-s", "-v"], check=False, capture_output=True, timeout=120).stdout
    for row in listed.split(b"\0"):
        tag, _, rest = row.partition(b" ")
        meta, _, name = rest.partition(b"\t")
        if tag != b"S" or not name:
            continue
        mode, blob = meta.split(b" ")[:2]
        target = copy / os.fsdecode(name)
        if target.exists() or target.is_symlink() or mode not in (b"100644", b"100755"):
            continue
        data = subprocess.run(["git", "-C", str(copy), "cat-file", "blob", blob.decode()], check=True, capture_output=True, timeout=120).stdout
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o755 if mode == b"100755" else 0o644)


class Runs:
    """The test runs of one session over ``stage``. Each run is in a copy of its own, kept until `stop` so that a job a run submitted to the
    test broker (``scripts/test submit``) still has its tree when the session waits for it."""

    def __init__(self, stage: str) -> None:
        self.stage = Path(stage)
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="poolhouse-tests-")))
        self.logs = state_home.state("isolation") / "test-runs"
        """Where the whole output of every run is kept, by name in the activity record (`isolation.test_run`), for the lead to read."""
        self.logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.Lock()
        self._count = 0
        self._started: list[subprocess.Popen[bytes]] = []
        self._jobs: dict[str, Path] = {}
        """The copy each submitted test job runs in, by its id."""
        self.origin = f"poolhouse-test-runs:{secrets.token_hex(8)}"
        """The origin every copy of this session names, so that its copies are one project to `scripts/test`: a job one run submitted is
        found by the next run's `wait`, and a pass one run stored is reused by the next."""

    def _copy(self) -> Path:
        with self._lock:
            self._count += 1
            copy = self.root / str(self._count)
        try:
            subprocess.run([*COPY, str(self.stage), str(copy)], check=True, capture_output=True, timeout=600)
            _given_back(copy)
            if (copy / ".git").is_dir():   # the copy's own git directory, never the stage's
                subprocess.run(["git", "-C", str(copy), "config", "remote.origin.url", self.origin], check=True, capture_output=True, timeout=60)
        except subprocess.SubprocessError as why:   # the bridge answers an OSError with its fixed sentence, and the detail goes to its log
            raise OSError(f"the stage could not be copied for a test run: {why}") from why
        return copy

    def _where(self, words: list[str]) -> Path:
        """The copy ``words`` run in: for a question about a job a run submitted (``scripts/test wait JOB``, ``result JOB``), the copy that
        submitted it, so that its files are judged as they were at the submit and not as the stage has them since; else a fresh copy."""
        if Path(words[0]).name == "test" and len(words) > 2 and words[1] in JOB_QUERIES:
            with self._lock:
                held = self._jobs.get(words[2])
            if held is not None:
                return held
        return self._copy()

    def __call__(self, argv: Sequence[str]) -> Mapping[str, Any]:
        """Run ``argv`` in its copy of the stage (`_where`): its exit status, the end of what it printed, and whether that end is all of it."""
        words = command_of(list(argv))
        copy = self._where(words)
        log = self.logs / f"{os.getpid()}-{copy.name}-{secrets.token_hex(4)}.log"
        with log.open("w+b") as out:
            log.chmod(0o600)
            process = platform.start_process(words, cwd=copy, env=_environment(copy), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            with self._lock:
                self._started.append(process)
            try:
                status: int | None = process.wait(timeout=MOST_SECONDS)
            except subprocess.TimeoutExpired:
                status = None
                with contextlib.suppress(OSError):
                    platform.terminate_process_group(process, force=True)
                process.wait()
            if status is None:
                out.write(f"\npoolhouse: the run was ended after {MOST_SECONDS:.0f}s\n".encode())
            out.flush()
            size = out.seek(0, os.SEEK_END)
            out.seek(max(size - OUTPUT * 4, 0))
            text = out.read().decode("utf-8", errors="replace")
        if Path(words[0]).name == "test" and words[1:2] == ["submit"] and status == 0 and (job := JOB.findall(text)):
            with self._lock:
                self._jobs[job[-1]] = copy
        return {"exit": 124 if status is None else status, "output": text[-OUTPUT:], "whole": size <= OUTPUT and len(text) <= OUTPUT, "log": str(log)}

    def stop(self) -> None:
        """End everything the runs started and remove the copies, when the launch ends: each run's process group, which holds what it left
        running, a test job it submitted among them (`scripts/test submit` outlives its command, so a session can `wait` for it)."""
        with self._lock:
            started = list(self._started)
        for process in started:
            with contextlib.suppress(OSError):
                platform.terminate_process_group(process, force=True)
        shutil.rmtree(self.root, ignore_errors=True)
