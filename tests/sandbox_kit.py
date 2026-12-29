"""Shared pieces for the sandbox tests: a fixture that skips without a real Seatbelt, a policy
for running this interpreter, and a loopback listener."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import psutil
import pytest

from poolhouse import sandbox
from poolhouse.sandbox import AllowUnsandboxed, Limits, Net, Policy, denial_log, process_tree, run
from poolhouse.sandbox.backend import (
    CUT_REFUSAL_LOG,
    CUT_UNTRACED_LOG,
    LOST_REFUSAL_LOG,
    NO_REFUSAL_LOG,
    SILENT_REFUSAL_LOG,
    UNPARSED_REFUSAL_LOG,
    Availability,
    Wrapped,
)
from poolhouse.sandbox.policies import SYSTEM_EXEC, interpreter_programs
from poolhouse.sandbox.seatbelt import Seatbelt


class UnreadableBackend:
    """A backend that confines nothing and cannot say what was refused."""

    name = "unreadable"
    confines_network = True

    def available(self):
        return Availability(True)

    def wrap(self, argv, policy):
        return Wrapped(list(argv), tag="unreadable")

    def watch(self, *_tag):
        return None

    def started(self, tag, pid):
        return None

    def denials(self, tag, since):
        return None

    def unreadable(self, tag):
        return LOST_REFUSAL_LOG

    def finish(self, *_tag):
        return None


class AbsentBackend(UnreadableBackend):
    """A backend that is not on this host: never available, and never asked to wrap."""

    name = "absent"

    def available(self):
        return Availability(False, "this backend is not on this host")

    def wrap(self, argv, policy):
        raise AssertionError("an absent backend is never asked to wrap a command")


class UnloggedBackend(UnreadableBackend):
    """A backend that confines nothing and keeps no refusal log by construction."""

    name = "unlogged"

    def unreadable(self, tag):
        return NO_REFUSAL_LOG


class CutBackend(UnreadableBackend):
    """A backend that confines nothing and lost a refusal report of the run's own to the kernel's length limit."""

    name = "cut"

    def unreadable(self, tag):
        return CUT_REFUSAL_LOG


class UntracedBackend(UnreadableBackend):
    """A backend that confines nothing and lost a refusal report that may or may not be the run's."""

    name = "untraced"

    def unreadable(self, tag):
        return CUT_UNTRACED_LOG


class SilentBackend(UnreadableBackend):
    """A backend that confines nothing and whose log never carried a report of what refused the run."""

    name = "silent"

    def unreadable(self, tag):
        return SILENT_REFUSAL_LOG


class UnparsedBackend(UnreadableBackend):
    """A backend that confines nothing and could not read a refusal report of the run's own."""

    name = "unparsed"

    def unreadable(self, tag):
        return UNPARSED_REFUSAL_LOG


class QuietBackend(UnreadableBackend):
    """A backend that confines nothing and whose log carries no refusal at all for the run."""

    name = "quiet"

    def denials(self, tag, since):
        return []


class RecordingBackend(UnreadableBackend):
    """A backend that remembers which runs it was asked to watch, which process each one started as and which it was told had ended."""

    name = "recording"

    def __init__(self):
        self.watched, self.finished, self.started_as = [], [], {}

    def watch(self, tag):
        self.watched.append(tag)

    def started(self, tag, pid):
        self.started_as[tag] = pid

    def finish(self, tag):
        self.finished.append(tag)


class UnreadFollower(process_tree._Follower):
    """A follower whose reader thread never runs: only `flush` takes in what the kernel reported."""

    def _read(self, queue):
        return


class UntrackableBackend(RecordingBackend):
    """A backend that confines nothing and cannot follow the process a run started as."""

    name = "untrackable"

    def started(self, tag, pid):
        self.pid = pid
        raise RuntimeError("the processes of the run cannot be followed")


LOCK_BASE = "/private/tmp/poolhouse-seatbelt-log"
"""One path for every test run on the machine, whatever ``TMPDIR`` each one was given."""
LOCK_TIMEOUT_S = 600.0
"""Seconds a test waits for the lock before it fails; a holder that exits lets go of it."""
LOCK_POLL_S = 0.02
_HELD: list[bool] = []


def _uid() -> int:
    return os.getuid()


def _open_lock(path: str) -> int:
    """The descriptor of the lock file ``path``, made for its owner when it is missing; fails the test when
    the path is a symbolic link, is not a regular file or belongs to another user, since the directory is
    one that every user can write to."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        why = "is a symbolic link" if exc.errno == errno.ELOOP else f"cannot be opened ({exc})"
        pytest.fail(f"the machine-wide Seatbelt log lock file {path} {why}", pytrace=False)
    with contextlib.ExitStack() as cleanup:
        cleanup.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != _uid():
            why = "is not a regular file" if not stat.S_ISREG(info.st_mode) else "is owned by another user"
            pytest.fail(f"the machine-wide Seatbelt log lock file {path} {why}", pytrace=False)
        cleanup.pop_all()
        return fd


def _lock(fd: int, mode: int, name: str) -> None:
    """Take the lock ``mode`` on ``fd``, failing the test when another test run holds it for `LOCK_TIMEOUT_S`."""
    import fcntl

    deadline = time.monotonic() + LOCK_TIMEOUT_S
    while True:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                pytest.fail(f"waited {LOCK_TIMEOUT_S:g} s for the machine-wide Seatbelt log {name} lock, "
                            f"which another test run holds", pytrace=False)
            time.sleep(LOCK_POLL_S)


@contextlib.contextmanager
def kernel_log(alone: bool = False) -> Iterator[None]:
    """Hold the machine-wide lock around a test that reads Seatbelt refusals (shared) or makes the kernel
    cut one off (alone): a cut report reaches every refusal stream on the machine. A test waiting to be
    alone holds back the ones that follow. A test takes the lock once: asking again fails the test."""
    import fcntl

    if _HELD:
        pytest.fail(f"this test already holds the Seatbelt log lock ({'alone' if _HELD[0] else 'shared'}) and asked for it "
                    f"again ({'alone' if alone else 'shared'}): a test takes `seatbelt` or `seatbelt_alone`, once", pytrace=False)
    held = []
    try:
        for name in ("gate", "lock"):
            held.append(_open_lock(f"{LOCK_BASE}.{name}"))
            _lock(held[-1], fcntl.LOCK_EX if alone else fcntl.LOCK_SH, name)
            if name == "gate" and not alone:
                fcntl.flock(held[-1], fcntl.LOCK_UN)
        _HELD.append(alone)
        try:
            yield
        finally:
            _HELD.pop()
    finally:
        for fd in held:
            os.close(fd)


def _held_backend(alone: bool) -> Iterator[Seatbelt]:
    backend = Seatbelt()
    state = backend.available()
    if not state.ok:
        pytest.skip(state.reason)
    with kernel_log(alone):
        yield backend


@pytest.fixture
def seatbelt() -> Iterator[Seatbelt]:
    """The real Seatbelt backend, or a skip where ``sandbox-exec`` does not exist; no test that makes the
    kernel cut a refusal report off runs meanwhile."""
    yield from _held_backend(False)


@pytest.fixture
def seatbelt_alone() -> Iterator[Seatbelt]:
    """The real Seatbelt backend, with no other test that reads refusals running meanwhile."""
    yield from _held_backend(True)


@pytest.fixture
def held() -> Callable[..., Policy]:
    """The kit's `policy`, for a test that takes it as a fixture."""
    return policy


def no_sandbox_here() -> AllowUnsandboxed | None:
    """None where a sandbox holds a network rule; elsewhere the named opt-out, so a test of something else
    can still start its server."""
    chosen = sandbox.backend()
    if chosen.available().ok and chosen.confines_network:
        return None
    return AllowUnsandboxed("this test host has no sandbox and the test is not about one")


def require_native_sandbox() -> None:
    """Skip native success tests when the host cannot run a confined process."""
    chosen = sandbox.backend()
    state = chosen.available()
    if not (state.ok and chosen.confines_network):
        pytest.skip(state.reason or "the sandbox of this computer holds no network rule")
    executable = os.path.realpath(shutil.which("true") or "/bin/true")
    held = Policy("native-probe", exec=(executable,), env={},
                  limits=Limits(wall_seconds=3, output_bytes=4096))
    result = sandbox.run([executable], held, diagnose="never")
    error = result.stderr.lower()
    namespace_denied = "namespace" in error and any(
        message in error for message in ("operation not permitted", "permission denied",
                                        "not allow non-privileged user namespaces"))
    if not result.ok and namespace_denied:
        pytest.skip(f"native sandbox namespace unavailable: {result.stderr.strip()[:300]}")
    assert result.ok, f"native sandbox probe failed: {result.stderr}"


def runtime_reads() -> list[str]:
    """What this interpreter needs read access to: its prefixes and Homebrew's libraries."""
    found = {os.path.realpath(sys.prefix), os.path.realpath(sys.base_prefix)}
    if Path("/opt/homebrew").is_dir():
        found.add("/opt/homebrew")
    return sorted(found)


def policy(*, read: list[Path | str] = (), write: list[Path | str] = (), net: Net | None = None,  # noqa: PLR0913
           env: dict[str, str] | None = None, limits: Limits | None = None,
           exec_: list[str] = (), python: bool = False,
           name: str = "test") -> Policy:
    """A policy that reads ``read``, writes ``write`` and runs the system tools; with
    ``python`` it also runs this interpreter."""
    runs = [*SYSTEM_EXEC, *exec_]
    reads = [str(p) for p in read]
    if python:
        runs.extend(interpreter_programs())   # a framework build's `python` hands on to Python.app, which must run too
        reads += runtime_reads()
    return Policy(name, read=tuple(reads), write=tuple(str(p) for p in write), exec=tuple(runs),
                  net=net or Net.deny(), env={"PATH": "/usr/bin:/bin", **(env or {})},
                  limits=limits or Limits(wall_seconds=30))


class Listener:
    """A loopback server on an ephemeral port that answers ``pong`` to every connection."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.accepted += 1
            conn.sendall(b"pong")
            conn.close()

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def listener() -> Iterator[Listener]:
    server = Listener()
    yield server
    server.close()


CONNECT = """
import socket, sys
s = socket.socket()
s.settimeout(3)
try:
    s.connect(("127.0.0.1", {port}))
    print("connected", s.recv(4).decode())
except OSError as e:
    print("refused", e.errno)
"""


WHOLE = 900
"""A path the kernel's report carries whole, tag line included."""


READER = '#include <stdio.h>\nint main(int c, char **v) { FILE *f = c > 1 ? fopen(v[1], "r") : 0; int k; if (!f) return 1; while ((k = fgetc(f)) != -1) putchar(k); return 0; }\n'
"""A program that prints the file it is given and ends with 1 where it cannot open it."""


def named_reader(root: Path, name: str) -> Path:
    """The program of `READER`, built as ``root/bin/<name>``. (A copy of /bin/cat is Apple's arm64e code, which a runner that is not Apple's own
    machine ends with SIGKILL once it is signed again, so no refusal of the sandbox is ever reported: run 49692424684.)"""
    program = root / "bin" / name
    program.parent.mkdir(parents=True, exist_ok=True)
    source = program.parent / "reader.c"
    source.write_text(READER)
    subprocess.run(["/usr/bin/clang", "-o", str(program), str(source)], capture_output=True, check=True)
    source.unlink()
    return program


def long_file(root: Path, size: int, wide: int = 0) -> Path:
    """A file outside every policy whose path is about ``size`` bytes long; its first ``wide`` directories are named with 80 euro signs."""
    path = root / "outside"
    for _ in range(wide):
        path = path / ("\u20ac" * 80)
    while (room := size - len(str(path).encode()) - 1) > 0:
        path = path / ("z" * min(200, room))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("the-secret-contents")
    return path


def accented_file(root: Path, odd: bool) -> Path:
    """A file outside every policy whose path is a run of ``z`` up to byte 900 (901 when ``odd``) and then 50 two-byte
    characters, so the kernel's cut of a report, which falls near byte 965, lands inside one of them in one of the two cases."""
    path = root / "outside"
    start = 900 + odd
    while (gap := start - 1 - len(str(path).encode())) > 201:
        path = path / ("z" * 100)
    path = path / ("z" * (gap - 1)) / ("\u00e9" * 50)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("the-secret-contents")
    return path


def refused_run(tmp_path: Path, target: Path, *listeners):
    """``(result, events)`` of a ``cat`` of ``target`` under a policy that reads only the project; each of ``listeners`` hears the events too."""
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    events: list[tuple[str, dict]] = []

    def hear(name: str, fields: dict) -> None:
        events.append((name, fields))
        for listener in listeners:
            listener(name, fields)

    return run(["/bin/cat", str(target)], policy(read=[project]), on_event=hear), events


def cut_report(pid: int = 4242) -> str:
    """The message the kernel logs for a refusal of a path too long to report whole: the tag line is gone."""
    return f"Sandbox: cat({pid}) deny(1) file-read-data /private/tmp/{'z' * 900}{denial_log.CUT_MARK}"


@pytest.fixture
def processes():
    """Starts a process that lives until the test ends; the test gets its ``Popen``."""
    started: list[subprocess.Popen] = []

    def start() -> subprocess.Popen:
        started.append(subprocess.Popen(["/bin/sleep", "60"]))
        return started[-1]

    yield start
    for proc in started:
        proc.kill()
        proc.wait()


def running(pid: int) -> bool:
    """Whether ``pid`` is a process that has not ended (one that has ended and not been waited for has). Asked of the system, which a fenced
    test run may do of its own processes and `ps` may not. One that was just killed is listed as running while it goes, so it is looked at
    for a quarter of a second."""
    until = time.monotonic() + 0.25
    while True:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return False
        except psutil.NoSuchProcess:
            return False
        if time.monotonic() >= until:
            return True
        time.sleep(0.005)


def gone_pid() -> int:
    """The pid of a process that has ended and been reaped."""
    proc = subprocess.Popen(["/usr/bin/true"])
    proc.wait()
    return proc.pid


def forge_cut_report(message: str) -> None:
    """What any local process can do: have the kernel log a report whose message is ``message``."""
    profile = f'(version 1)(deny default (with message "{message}"))'
    subprocess.run([denial_log.SANDBOX_EXEC, "-p", profile, "--", denial_log.PROBE_PROGRAM],
                   stdin=subprocess.DEVNULL, capture_output=True, check=False)


def beside(tmp_path: Path, hostile, *, script: str = "sleep 2; exit 1", via=None):
    """``(hostile's value, the result of a run that was going meanwhile)``: ``hostile`` runs half a second into it."""
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    found = []
    thread = threading.Thread(target=lambda: found.append(
        run(["/bin/sh", "-c", script], policy(read=[project]), diagnose="always", via=via)))
    thread.start()
    try:
        time.sleep(0.5)
        value = hostile()
    finally:
        thread.join()
    return value, found[0]
