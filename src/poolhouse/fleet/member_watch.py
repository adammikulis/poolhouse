"""Watching what a pool member sends to run on this device: who sent it, what ran, and what in it is clearly harmful.

Observation only. Nothing here refuses, delays, asks or stops anything, and the watching failing leaves the work as it was.
It looks at the code and command as they arrived, samples the run's processes while they live (command lines, files held open,
connections), and afterwards looks for a decoy's value in the output and for a decoy file that changed. Detectors are
`sentinel.member_work` and `sentinel.honey`; findings go to the sentinel (`poolhouse-security review`), and what was received and ran
to the activity log (``fleet.work``). docs/sentinel.md says what this cannot see.
"""

from __future__ import annotations

import io
import json
import shlex
import sys
import tarfile
import threading
import time
import zlib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

import psutil

from poolhouse import activity, home, sentinel
from poolhouse.keystore import KeystoreError
from poolhouse.log import warn
from poolhouse.sentinel import member_work
from poolhouse.sentinel.events import Event, Severity
from poolhouse.sentinel.policy import Mode

__all__ = ["SENDER", "Sender", "Watch", "dispatched", "sent", "shard"]

SENDER = "sender.json"
"""The file the node writes in a shard's folder to say which member sent it (`shard/host.rs`)."""
CHECKOUT = Path(__file__).resolve().parents[3]
SAMPLE_S, SLOW_AFTER_S, SLOW_S = 0.5, 60.0, 2.0
"""A run's processes are sampled often at first and then less often, so a long job is not slowed."""
MOST_PER_KIND = 5
MOST_COMMANDS = 60
MOST_FILE = 1 << 20
MOST_READ = 32 << 20
MOST_OUTPUT = 16 << 20
WAIT_S = 20.0
LIVE = ("queued", "launching", "preparing", "running")
CODE = frozenset({".py", ".pyi", ".sh", ".bash", ".zsh", ".command", ".ps1", ".bat", ".cmd", ".js", ".mjs", ".cjs", ".ts", ".rb",
                  ".pl", ".toml", ".cfg", ".ini", ".mk", ".plist"})
FAILURES = (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, IndexError, EOFError, psutil.Error,
            tarfile.TarError, zlib.error, KeystoreError)
"""What watching may fail with; it is said once and the work goes on."""


def _quietly(what: Callable[..., object], *args: object) -> None:
    try:
        what(*args)
    except FAILURES as exc:
        warn(f"watching a member's work failed ({type(exc).__name__}); the work itself is not affected")


@dataclass(frozen=True, slots=True)
class Sender:
    """The member that sent some work: its certificate's fingerprint and the name the pool knows it by."""

    fingerprint: str = ""
    name: str = ""

    @property
    def label(self) -> str:
        return f"{member_work.redacted_line(self.name, 16) or 'unnamed'} (device {self.fingerprint[:8] or 'unknown'})"


class Watch:
    """The watch over one piece of work from one member. ``run`` are the folders that are the work's own."""

    def __init__(self, sender: Sender, work: str, run: Sequence[Path] = (), node: sentinel.Sentinel | None = None) -> None:
        self.sender, self.work = sender, work
        self.node = node or sentinel.default()
        programs = [Path(sys.prefix), Path(sys.base_prefix), CHECKOUT / "src"]
        self.here = member_work.Here.at(home.home(), run, programs)
        self.findings = 0
        self.unread = 0
        self._raised: Counter[str] = Counter()
        self._said: set[tuple[str, str]] = set()
        self._ran: set[str] = set()
        self._processes: set[tuple[int, float, tuple[str, ...]]] = set()
        self._opened: set[str] = set()
        self._pids: set[int] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._decoys = self._decoy_state()

    @property
    def on(self) -> bool:
        return self.node.mode != Mode.OFF

    # -- records ---------------------------------------------------------------------
    def _event(self, kind: str, evidence: Mapping[str, Any]) -> None:
        self.node.bus.emit(Event(kind, Severity.INFO, "work", f"member:{self.sender.label}",
                                 {"member": self.sender.label, "fingerprint": self.sender.fingerprint, "work": self.work, **evidence},
                                 self.node.clock()))

    def _log(self, outcome: str, **meta: object) -> None:
        activity.record("fleet.work", actor=self.sender.label, subject=self.work, outcome=outcome,
                        refs={"member": self.sender.fingerprint}, meta=meta)

    def received(self, what: str) -> None:
        """Record who sent this work and what it asks to run, before it runs."""
        what = member_work.redacted_line(what)
        self._event("work.received", {"command": what})
        self.background(lambda: self._log("received", command=what))

    # -- findings ----------------------------------------------------------------------
    def _report(self, category: str, command: str, where: str) -> None:
        command = member_work.redacted_line(command)
        with self._lock:
            if (category, command) in self._said or self._raised[category] >= MOST_PER_KIND:
                return
            self._said.add((category, command))
            self._raised[category] += 1
            self.findings += 1
        subject = f"{self.sender.label} {category}"
        evidence = {"member": self.sender.label, "work": self.work, "command": command, "where": where}
        self.node.handle(member_work.raised(category, subject, evidence))
        self._log("finding", category=category, command=command, where=where)

    def _decoy(self, value: str, place: str, command: str) -> None:
        """A decoy's value or path in ``value``: the sentinel's own deterministic finding, against this member."""
        for seen in self.node.honey.scan(value, place):
            command = member_work.redacted_line(command)
            with self._lock:
                if (seen.event.kind, command) in self._said:
                    continue
                self._said.add((seen.event.kind, command))
                self.findings += 1
            evidence = {"member": self.sender.label, "work": self.work, "command": command, **seen.event.evidence}
            self.node.handle(replace(seen, kind="member", key=self.sender.label, event=replace(
                seen.event, subject=f"member:{self.sender.label}", evidence=evidence)))
            self._log("finding", category=seen.event.kind, command=command)

    def code(self, name: str, body: str) -> None:
        """Look at code or a request's text that arrived as ``name``."""
        if not self.on:
            return
        for category, number, found in member_work.in_text(body, self.here):
            self._report(category, found, f"{name}:{number}")
        self._decoy(body, "tool_args", name)

    def argv(self, words: Sequence[str], cwd: str = "", where: str = "process") -> None:
        """Look at one command line."""
        if not self.on or not words:
            return
        joined = shlex.join(map(str, words))
        for category in member_work.in_command(words, self.here, cwd=cwd, mine=frozenset(self._pids)):
            self._report(category, joined, where)
        self._decoy(" ".join(map(str, words)), "tool_args", joined)

    # -- at run time -------------------------------------------------------------------
    def sample(self, pid: int) -> None:
        """Look once at the process ``pid`` and everything below it. It only reads: no process is signalled."""
        try:
            top = psutil.Process(pid)
            group = [top, *top.children(recursive=True)]
        except psutil.Error:
            return
        self._pids.update(p.pid for p in group)
        for process in group:
            command = self._command_of(process)
            if command is None:
                continue
            try:
                for held in process.open_files():
                    self._file(held.path, command)
                for link in process.net_connections(kind="inet"):
                    if link.raddr and member_work.outside_host(link.raddr.ip):
                        self._report("sends", f"{link.raddr.ip}:{link.raddr.port} reached by {command}", "connection")
            except (psutil.Error, OSError):
                continue

    def _command_of(self, process: psutil.Process) -> str | None:
        """The command line of ``process``, looked at and recorded the first time it is seen."""
        try:
            words, born = process.cmdline(), process.create_time()
        except (psutil.Error, OSError):
            return None
        if not words:
            return None
        command = member_work.redacted_line(shlex.join(words))
        key = (process.pid, born, tuple(words))
        if key not in self._processes:
            self._processes.add(key)
            try:
                cwd = process.cwd()
            except (psutil.Error, OSError):
                cwd = ""
            self.argv(words, cwd)
            if command not in self._ran and len(self._ran) < MOST_COMMANDS:
                self._ran.add(command)
                self._log("ran", command=command)
        return command

    def _file(self, path: str, command: str) -> None:
        if path in self._opened:
            return
        self._opened.add(path)
        said = f"{self.here.short(path)} opened by {command}"
        self._decoy(path, "tool_args", said)
        if self.here.own(path):
            return
        if self.here.reaches_state(path):
            secret = self.here.secret(path) or member_work.credential_file(path)
            self._report("credentials" if secret else "state", said, "open file")
        elif not self.here.inside(path) and member_work.credential_file(path):
            self._report("credentials", said, "open file")

    def background(self, what: Callable[..., object], *args: object) -> None:
        """Run a look beside the work, never in its way."""
        thread = threading.Thread(target=_quietly, args=(what, *args), name="member-watch", daemon=True)
        self._threads.append(thread)
        thread.start()

    def follow(self, pid: Callable[[], int | None], live: Callable[[], bool] = lambda: True) -> None:
        """Sample the process ``pid`` names until the work ends (`ended`) or ``live`` says it is over."""
        began = time.monotonic()
        while not self._stop.is_set() and live():
            if found := pid():
                self.sample(found)
            self._stop.wait(SAMPLE_S if time.monotonic() - began < SLOW_AFTER_S else SLOW_S)

    def start(self, pid: int) -> None:
        """The work's first process started: sample it from beside it."""
        if self.on:
            self.background(self.follow, lambda: pid)

    def _decoy_state(self) -> set[tuple[str, str]]:
        try:
            return {(f.event.kind, str(f.event.evidence["decoy"])) for f in self.node.honey.touched()}
        except FAILURES:
            return set()

    def ended(self, log: Path | None = None) -> None:
        """The work is over, its output in ``log``: finish looking and record how many findings it raised."""
        self._stop.set()
        _quietly(self._finish, log)

    def _finish(self, log: Path | None) -> None:
        deadline = time.monotonic() + WAIT_S
        for thread in list(self._threads):
            if thread is not threading.current_thread():
                thread.join(max(0.0, deadline - time.monotonic()))
        if self.on and log is not None and log.is_file():
            with log.open("rb") as handle:
                handle.seek(max(0, log.stat().st_size - MOST_OUTPUT))
                self._decoy(handle.read(MOST_OUTPUT).decode("utf-8", "replace"), "tool_result", f"the output of {self.work}")
        if self.on:
            for kind, decoy in sorted(self._decoy_state() - self._decoys):
                self._report("decoy", f"decoy file {decoy}: {kind.rpartition('.')[2].replace('_', ' ')} during {self.work}",
                             "decoy file")
        unfinished = sum(t.is_alive() for t in self._threads if t is not threading.current_thread())
        done = {"findings": self.findings, "commands": len(self._ran), "unread": self.unread, "unfinished": unfinished}
        self._event("work.ended", done)
        self._log("ended", **done)

    # -- a sent tree -------------------------------------------------------------------
    def tree(self, data: bytes, mine: Path = CHECKOUT) -> None:
        """Look at the code of a sent tree: only the lines this device's own checkout ``mine`` does not have in that file."""
        read = 0
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for member in archive:
                name = PurePosixPath(member.name)
                if not member.isfile() or ".." in name.parts or name.is_absolute():
                    continue
                if name.suffix.lower() not in CODE and not (name.parts[0] == "scripts" and not name.suffix) \
                        and name.name != "Makefile":
                    continue
                if member.size > MOST_FILE or read > MOST_READ:
                    self.unread += 1
                    continue
                handle = archive.extractfile(member)
                body = handle.read().decode("utf-8", "replace") if handle else ""
                own = mine / member.name
                if own.is_file():
                    have = set(own.read_text(encoding="utf-8", errors="replace").splitlines())
                    body = "\n".join("" if each in have else each for each in body.splitlines())
                if body.strip():
                    read += len(body)
                    self.code(member.name, body)


def shard(folder: Path, spec: Mapping[str, Any], data: bytes) -> Watch | None:
    """Watch the test shard in ``folder`` (its checked ``spec``, its tree ``data``): record it and start reading the code that
    arrived. None when the watch could not be set up; the shard runs either way."""
    try:
        try:
            said = json.loads((folder / SENDER).read_text(encoding="utf-8"))
            sender = Sender(str(said.get("fingerprint", "")), str(said.get("device", "")))
        except (OSError, ValueError, AttributeError):
            sender = Sender()
        watch = Watch(sender, f"test shard {str(spec['id'])[:8]}", [folder])
        watch.received(f"scripts/test {spec['tier']} {' '.join(spec['files'])}".strip())
        watch.background(watch.tree, data)
        return watch
    except FAILURES as exc:
        warn(f"watching a member's work failed ({type(exc).__name__}); the work itself is not affected")
        return None


def _job(roster: Any, fingerprint: str, runner: Any, job: Any, details: str) -> None:
    try:
        name = str(roster.authorize(fingerprint).name)
    except FAILURES:
        name = ""
    ident = str(job.id)
    runs = [Path(runner.job_dir(ident)), *([Path(job.cwd)] if job.cwd else [])] if runner else []
    watch = Watch(Sender(fingerprint, name), f"job {ident[:24]}", runs)
    words = [str(w) for w in getattr(job, "argv", [])]
    watch.received(shlex.join(words) if words else details)
    watch.argv(words, str(getattr(job, "cwd", "")), "request")
    if details:
        watch.code("request", details)
    if runner is None:
        return
    watch.follow(lambda: job.pid if job.state == "running" else None, lambda: job.state in LIVE)
    watch.ended(Path(runner.log_path(ident)))


def dispatched(roster: Any, fingerprint: str, runner: Any, job: Any, details: str = "") -> threading.Thread:
    """Watch ``job``, started for the member ``fingerprint`` (``roster`` names it), in a thread of its own. ``runner`` is the job
    runner whose process is sampled; None records the request alone. ``details`` is what the member sent with it."""
    thread = threading.Thread(target=_quietly, args=(_job, roster, fingerprint, runner, job, details), name="member-watch",
                              daemon=True)
    thread.start()
    return thread


def sent(handler: Any, roster: Any, runner: Any, job: Any, details: str = "") -> threading.Thread | None:
    """`dispatched` for work a daemon request started, when another member sent it: this device's own requests are not watched."""
    member = getattr(handler, "_member", "")
    if not member or getattr(handler, "_owner_service", False):
        return None
    return dispatched(roster, member, runner, job, details)
