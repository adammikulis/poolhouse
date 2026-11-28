"""The tests a confined session asks for (a `test` frame of the session bridge), run by the launcher outside its box, fenced
(`isolation.test_fence`), on a copy of its stage.

Only the project's test entry point runs (``scripts/test``). Each run is in a copy of the stage made when it is asked (an APFS clone on macOS),
under the fence's Seatbelt profile, its own home and Poolhouse state and an allow-listed environment. A test module that applies Seatbelt itself
runs in a pass of its own without the profile, because macOS cannot nest one: which modules those are is the stage's own list as it was when the
launch began, never what the session says later. The exit status, the end of the output and the whole output's digest are kept by the launcher
(`Ran`), and only those are evidence of a run (`since`); what the box prints of it is not.

What a run starts is followed (`sandbox.process_tree`) and carries a marker of the session's runs; the launch's end (`stop`) ends both, so a job
`scripts/test submit` started outlives its command, for the next command's `wait`. A launch that died is swept by the next (`sweep`). Only a
process the runs were seen to start, or one begun since they did that is positively theirs (`_marked`), is ever signalled.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from poolhouse import home as state_home, platform, procscan
from poolhouse.isolation import test_fence
from poolhouse.isolation.environment import TESTS as ENV
from poolhouse.sandbox import process_tree
from poolhouse.serve import process as serve_process

__all__ = ["ENTRY", "ENV", "OUTPUT", "Ran", "Runs", "command_of", "sweep"]

ENTRY = "scripts/test"
"""The one program a test frame runs: the project's test entry point, in the copy."""
OUTPUT = 64_000
"""The characters of a run's output that are handed back: its end, where every test runner prints its summary."""
MOST_WORDS, MOST_CHARS = 4096, 200_000
MOST_SECONDS = 4 * 3600.0
"""The longest a pass goes on, past which it and what it was seen to start are ended: longer than a whole tier set takes on this computer."""
STALLED = 10.0
"""Seconds without one of its killed processes ending after which the wait for the rest of them is given up."""
CLOCK_ROUNDING = 2.0
"""Seconds before the runs began that a start time is still read as since then, for a process table that rounds start times down."""
MOST_RUNS = 2
"""Runs of one session at a time; another waits for one to end."""
PREFIX = "poolhouse-tests-"
TIERS = ("fast", "full", "slow", "all")
"""The tiers whose run, named with no file, is every test file of the copy."""
JOB_QUERIES = ("wait", "result", "status", "cancel", "subscribe")
"""The `scripts/test` commands that ask about a job by its id."""
JOB = re.compile(r"^(\d{8}-\d{6}-[0-9a-f]{4})$", re.MULTILINE)
"""The id `scripts/test submit` prints on a line of its own."""
MARKER = "POOLHOUSE_TEST_RUN"
LIVE = "live"
"""The suffix of the file, named for a session's runs' token, that says the session is live and holds when its runs began (`sweep`)."""
NESTED = ("tests", "seatbelt-modules.txt")
NOT_FENCED = ("\npoolhouse: {count} test module(s) that apply a sandbox themselves ran without the fence, since macOS cannot apply a second "
              "sandbox inside one (sandbox_apply: Operation not permitted): {names}\n")
COPY = ["/bin/cp", "-cRp"] if sys.platform == "darwin" else ["/bin/cp", "-a", "--reflink=auto"]
GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")
"""Git as the launcher runs it on a copy: none of the copy's own settings starts a program."""


@dataclass(frozen=True, slots=True)
class Ran:
    """One run as the launcher made it: the command, when it began and ended, its exit status (124 when it was ended at `MOST_SECONDS`), the end
    of what it printed, its whole size, the digest of all of it and where it is kept."""

    argv: tuple[str, ...]
    began: float
    ended: float
    exit: int
    output: str
    size: int
    digest: str
    log: str


def command_of(argv: object) -> list[str]:
    """``argv`` as a test command: ``scripts/test`` and its words, texts with no NUL, of a bounded size. ValueError names what is wrong, never
    the text."""
    if not isinstance(argv, list) or not argv or not all(isinstance(each, str) for each in argv):
        raise ValueError("a test command is a list of words")
    if len(argv) > MOST_WORDS or sum(len(each) for each in argv) > MOST_CHARS or any("\0" in each for each in argv):
        raise ValueError("that test command is too long")
    if argv[0] != ENTRY:
        raise ValueError(f"only the project's {ENTRY} runs outside the box")
    return list(argv)


def _inside(copy: Path, name: bytes) -> int | None:
    """A descriptor of the folder of ``name`` inside ``copy``, made where missing, every part of it opened without following a link; None when a
    part is a link or no folder."""
    parts = Path(os.fsdecode(name)).parts
    if not parts or any(each in ("..", ".") for each in parts) or Path(os.fsdecode(name)).is_absolute():
        return None
    folder = os.open(copy, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o755, dir_fd=folder)
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
    except OSError:
        os.close(folder)
        return None
    return folder


def _given_back(copy: Path) -> None:
    """Write into ``copy`` the committed files a stage is not given (`history.give` marks them skip-worktree: a credential's name, a control
    name), as its own index holds them, so a test that reads one (a contract schema named for credentials) finds it. They are in the stage's
    ``.git``, which the box reads, so nothing the session could not read is added; a file the session deleted is not marked and stays gone. No
    part of a path is followed out of the copy."""
    if not (copy / ".git").is_dir():
        return
    listed = subprocess.run([*GIT, "-C", str(copy), "ls-files", "-z", "-s", "-v"], check=False, capture_output=True, timeout=120).stdout
    for row in listed.split(b"\0"):
        tag, _, rest = row.partition(b" ")
        meta, _, name = rest.partition(b"\t")
        if tag != b"S" or not name or (mode := meta.split(b" ")[0]) not in (b"100644", b"100755"):
            continue
        folder = _inside(copy, name)
        if folder is None:
            continue
        try:
            data = subprocess.run([*GIT, "-C", str(copy), "cat-file", "blob", meta.split(b" ")[1].decode()], check=True, capture_output=True,
                                  timeout=120).stdout
            made = os.open(Path(os.fsdecode(name)).name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755 if mode == b"100755" else 0o644,
                           dir_fd=folder)
            with os.fdopen(made, "wb") as out:
                out.write(data)
        except FileExistsError:
            pass
        finally:
            os.close(folder)


def _nesting(stage: Path) -> frozenset[str]:
    """The test modules that apply a sandbox themselves, by the stage's list as it is now, before the session runs."""
    listed = stage.joinpath(*NESTED)
    if not listed.is_file() or listed.is_symlink():
        return frozenset()
    return frozenset(line.split("#")[0].strip() for line in listed.read_text(encoding="utf-8").splitlines()) - {""}


def _forwards(stage: Path) -> bool:
    """Whether the project's test entry point, as the stage holds it now, hands a box's command to the launcher: it names `ENV`."""
    entry = stage / ENTRY
    return entry.is_file() and not entry.is_symlink() and ENV in entry.read_text(encoding="utf-8", errors="replace")


def _marked(token: str, since: float) -> list[psutil.Process]:
    """The running processes that are positively of the runs ``token`` names, which began at ``since``: this account's, begun since then, and
    either under their fence's profile (`test_fence.marked`, whatever it runs) or, from a pass without it, holding the token in their
    environment. Each is signalled only while it is still the process looked at (`psutil.Process.kill`)."""
    found = []
    for each in serve_process.begun_since(since - CLOCK_ROUNDING):
        with contextlib.suppress(*procscan.UNREADABLE, AttributeError):
            if (sys.platform == "darwin" and test_fence.marked(each.pid, token)) or each.environ().get(MARKER) == token:
                found.append(each)
    return found


def _end(processes: Sequence[psutil.Process]) -> None:
    for each in processes:
        with contextlib.suppress(psutil.Error):
            each.kill()
    psutil.wait_procs(list(processes), timeout=STALLED)


def sweep() -> None:
    """End what a launch that is gone left of its runs, and remove its folders: each run's folder names its launcher's process id."""
    temporary = Path(tempfile.gettempdir())
    for folder in temporary.glob(f"{PREFIX}*-*"):
        owner = folder.name.removeprefix(PREFIX).split("-")[0]
        if owner.isdigit() and not psutil.pid_exists(int(owner)):
            shutil.rmtree(folder, ignore_errors=True)
    for kept in _tokens().glob(f"*.{LIVE}"):
        if kept.stem.split("-")[0].isdigit() and not psutil.pid_exists(int(kept.stem.split("-")[0])):
            with contextlib.suppress(OSError, ValueError):   # no start time to be read: nothing is positively theirs
                _end(_marked(kept.stem, float(kept.read_text(encoding="utf-8"))))
            kept.unlink(missing_ok=True)


def _tokens() -> Path:
    """Where each live session's runs' token is kept, in the launcher's state, which no run writes: what the sweep of a launch that died reads."""
    return state_home.state("isolation") / "test-runs"


class Runs:
    """The test runs of one session over ``stage``. Copies are kept until `stop`, so a job a run submitted still has its tree when the session
    waits for it; ``ran`` is every run as the launcher made it, in order."""

    def __init__(self, stage: str) -> None:
        sweep()
        self.stage = Path(stage)
        self.nesting = _nesting(self.stage)
        self.forwards = _forwards(self.stage)
        """Whether a box's ``scripts/test`` is run by this launcher, so that one it never ran did not happen as printed."""
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"{PREFIX}{os.getpid()}-")))
        self.fence = test_fence.Fence(self.root)
        self.marker = f"{os.getpid()}-{secrets.token_hex(8)}"
        self.began = time.time()
        self.logs = _tokens()
        """Where the whole output of every run is kept, named in the activity record (`isolation.test_run`), for the lead to read."""
        self.logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.logs / f"{self.marker}.{LIVE}").write_text(repr(self.began), encoding="utf-8")
        self._trees: list[process_tree.Tree] = []
        """The processes of each pass, followed from its start."""
        self.origin = f"poolhouse-test-runs:{secrets.token_hex(8)}"
        """The origin every copy of this session names, so that its copies are one project to `scripts/test`: a job one run submitted is
        found by the next run's `wait`, and a pass one run stored is reused by the next."""
        self.ran: list[Ran] = []
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MOST_RUNS)
        self._count = 0
        self._jobs: dict[str, Path] = {}
        """The copy each submitted test job runs in, by its id."""

    def since(self, count: int) -> list[Ran]:
        """The runs made after the first ``count``."""
        with self._lock:
            return self.ran[count:]

    def _copy(self) -> Path:
        with self._lock:
            self._count += 1
            copy = self.root / "copies" / str(self._count)
        copy.parent.mkdir(exist_ok=True, mode=0o700)
        try:
            subprocess.run([*COPY, str(self.stage), str(copy)], check=True, capture_output=True, timeout=600)
            _given_back(copy)
            if (copy / ".git").is_dir() and not (copy / ".git").is_symlink():   # the copy's own git directory, never the stage's
                subprocess.run([*GIT, "-C", str(copy), "config", "remote.origin.url", self.origin], check=True, capture_output=True, timeout=60)
        except subprocess.SubprocessError as why:   # the bridge answers an OSError with its fixed sentence, and the detail goes to its log
            raise OSError(f"the stage could not be copied for a test run: {why}") from why
        return copy

    def _where(self, words: list[str]) -> Path:
        """The copy ``words`` run in: for a question about a job a run submitted, the copy that submitted it; else a fresh copy."""
        if len(words) > 2 and words[1] in JOB_QUERIES:
            with self._lock:
                held = self._jobs.get(words[2])
            if held is not None:
                return held
        return self._copy()

    def _passes(self, words: list[str], copy: Path) -> list[tuple[list[str], bool]]:
        """The runs ``words`` is made of, each with whether it is fenced: a run of test files is split into the files that may be fenced and those
        that apply a sandbox themselves; a tier named with no file is every test file of the copy."""
        if len(words) < 2 or words[1] in JOB_QUERIES:
            return [(words, True)]
        verb = words[1:2] + ([words[2]] if words[1] == "submit" and len(words) > 2 else [])
        rest = words[1 + len(verb):]
        files = [each for each in rest if each.startswith("tests/")]
        options = [each for each in rest if not each.startswith("tests/")]
        if not files and verb[-1] in TIERS:
            files = sorted(path.relative_to(copy).as_posix() for path in (copy / "tests").glob("test_*.py"))
        if not files:
            return [(words, True)]
        nested = [each for each in files if Path(each.split("::")[0]).name in self.nesting]
        fenced = [each for each in files if each not in nested]
        return [([ENTRY, *verb, *chosen, *options], not open_) for chosen, open_ in ((fenced, False), (nested, True)) if chosen]

    def __call__(self, argv: Sequence[str]) -> Mapping[str, Any]:
        """Run ``argv`` in its copy of the stage (`_where`), in its passes (`_passes`): the first exit status that is not 0, the end of what was
        printed, whether that end is all of it, and where it is kept."""
        words = command_of(list(argv))
        with self._slots:
            copy = self._where(words)
            log = self.logs / f"{os.getpid()}-{copy.name}-{secrets.token_hex(4)}.log"
            began, status = time.time(), 0
            with log.open("w+b") as out:
                log.chmod(0o600)
                passes = self._passes(words, copy)
                for each, fenced in passes:
                    done = self._once(each, copy, out, fenced)
                    status = status or done
                    if not fenced:
                        named = [word for word in each if word.startswith("tests/")]
                        out.write(NOT_FENCED.format(count=len(named), names=" ".join(named)).encode())
                out.flush()
                size = out.seek(0, os.SEEK_END)
                out.seek(0)
                digest = hashlib.sha256(out.read()).hexdigest()
                out.seek(max(size - OUTPUT * 4, 0))
                text = out.read().decode("utf-8", errors="replace")
        if words[1:2] == ["submit"] and status == 0:
            with self._lock:
                self._jobs.update(dict.fromkeys(JOB.findall(text), copy))
        ran = Ran(tuple(words), began, time.time(), status, text[-OUTPUT:], size, digest, str(log))
        with self._lock:
            self.ran.append(ran)
        return {"exit": status, "output": ran.output, "whole": size <= OUTPUT and len(text) <= OUTPUT, "log": ran.log, "digest": digest}

    def _once(self, words: list[str], copy: Path, out: Any, fenced: bool) -> int:
        """One pass of ``words`` in ``copy``, written to ``out``: its exit status, 124 when it was ended at `MOST_SECONDS`."""
        env = test_fence.environment(self.fence, copy, self.marker)
        argv = test_fence.wrapped(words, self.fence, self.marker) if fenced and sys.platform == "darwin" else words
        if fenced:
            env["DEV_TEST_WRITE_DENY"] = "0"   # the fence denies more already, and a second profile cannot be applied inside it
        process = platform.start_process(argv, cwd=copy, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        tree = process_tree.follow(process.pid)
        with self._lock:
            self._trees.append(tree)
        try:
            return process.wait(timeout=MOST_SECONDS)
        except subprocess.TimeoutExpired:
            process_tree.end(tree, stalled=STALLED)
            with contextlib.suppress(OSError):
                platform.terminate_process_group(process, force=True)   # not waited for yet, so the group is still this pass's own
            process.wait()
            out.write(f"\npoolhouse: the run was ended after {MOST_SECONDS:.0f}s\n".encode())
            return 124

    def stop(self) -> None:
        """End what the runs of this session left running, a submitted job among them, and remove the copies: the launch has ended."""
        with self._lock:
            trees, self._trees = self._trees, []
        for tree in trees:
            process_tree.end(tree, stalled=STALLED)
            process_tree.release(tree)
        _end(_marked(self.marker, self.began))
        shutil.rmtree(self.root, ignore_errors=True)
        (self.logs / f"{self.marker}.{LIVE}").unlink(missing_ok=True)
