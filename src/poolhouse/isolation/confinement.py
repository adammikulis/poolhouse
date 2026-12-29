"""The choke point of the isolated launcher: `prepare` builds one confinement and proves it, and `Confinement.popen` is the only way a coding harness
starts (docs/design-isolated-launcher.md, I1, I2, 3.3 and 10).

A launcher gives `prepare` a `Plan`: the harness and the project, the model it was leased, the handlers of the hook and the workspace verbs (closed
over the launch's own helper identity), and `render`, which makes the harness's files and command line from the parts only `prepare` knows (the home,
the bridge's socket, the client). `prepare` stages the project, starts the model bridge and the session bridge, writes the rendered files read-only,
builds the allow-list environment and the profile, and runs the proof. A profile that does not hold raises `IsolationFailed` and nothing else starts;
a computer that cannot confine raises `IsolationRefused` before anything is made. `Confinement.popen` starts the harness under that one profile,
followed from its first instruction, and attests the live process; `close` ends every process of the session, publishes the last turn and removes
what the launch made. Nothing here asks, waits or reads a terminal.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

import psutil

from poolhouse import activity, coding_policy, folders, home as state_home, loopback_window
from poolhouse.activity import source_snapshot
from poolhouse.isolation import (
    client as client_module,
    closed_box,
    history,
    preflight,
    prompt_watch,
    proof_windows,
    session_verbs,
    test_run,
    toolchain,
)
from poolhouse.isolation.attestation import attest
from poolhouse.isolation.bounds import Bounds, Watch, derive
from poolhouse.isolation.capability import require_capable, uncovered
from poolhouse.isolation.environment import Inputs, environment
from poolhouse.isolation.grants import Grant
from poolhouse.isolation.model_bridge import Lease, ModelBridge
from poolhouse.isolation.notices import HEAD, Notice
from poolhouse.isolation.ports import PortBridge
from poolhouse.isolation.profile import (
    Profile,
    build,
    granted_reads,
    search_path,
)
from poolhouse.isolation.proof import Proof, Services, run as run_proof
from poolhouse.isolation.publication import Refusal
from poolhouse.isolation.refusals import IsolationFailed
from poolhouse.isolation.session_bridge import Handlers, SessionBridge, Terms
from poolhouse.isolation.spec import Spec
from poolhouse.isolation.workspace import Launch, Published, Session, Turn, tally
from poolhouse.sandbox import (
    Started,
    process_tree,
    spawn,
    windows,
    windows_container,
)
from poolhouse.sandbox.run import HOOKS
from poolhouse.serve import leases

__all__ = ["SERVER", "Confinement", "Context", "Made", "Plan", "Rendering", "install_tree", "prepare"]

CLIENT = "client.py"
SERVER = "lead"
"""The name of the one MCP server a harness has: its tools are `mcp__lead__ask` and `mcp__lead__note` (OpenCode: `lead_ask`, `lead_note`)."""
SYSTEM_ROOTS = frozenset({"/", "/usr", "/usr/local", "/opt", "/opt/homebrew", "/Library", "/System", "/bin", "/sbin"})
"""A directory that is a system tree, never a harness's own install tree."""
HARNESS_DIRECTORIES = {"claude": ".claude-config", "codex": ".codex-home", "pi": ".pi-config", "opencode": ".opencode-config"}
"""Where each harness keeps what it writes, inside the agent home."""
Decide = Callable[[str, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class Context:
    """What a harness's files and command line are made from: the places `prepare` made, and the one client the harness's hooks, its shims and its
    MCP server run. The launcher's own identity and the bridge's token appear in none of it: the socket path and the launcher's process id are the
    whole of what the client needs."""

    home: Path
    config: Path
    stage: str
    python: str
    client: str
    socket: str
    pid: int
    base_url: str
    alias: str
    window: int
    token: str = ""
    """The bridge token the harness holds, for a harness that reads its key from a file and not from a variable (Pi). Never printed, never logged."""
    server_socket: str = ""
    """Where a harness's own server listens on macOS, whose box binds no address: a Unix socket in a private folder of this launch, granted to a
    rendering that says it `Rendering.serves`. Empty where the box has a loopback of its own (Linux)."""
    temp: str = ""
    """The launch's own temporary folder, the box's ``TMPDIR``; empty where the agent home's holds the temporary files (Linux)."""
    closed: bool = False
    """A closed Windows box: a harness whose runtime cannot start a stdio MCP server there (Codex) is told to reach `lead` from its shell."""

    def client_argv(self, *words: str) -> list[str]:
        """The command a confined process runs to reach the session bridge: ``words`` are the client's own (`hook pre`, `workspace inbox`, `mcp`)."""
        utf8 = ("-X", "utf8") if os.name == "nt" else ()   # a harness writes UTF-8, which is not what Windows reads a pipe as by itself
        return [self.python, "-I", *utf8, self.client, "--socket", self.socket, "--pid", str(self.pid), *words]

    def hook(self, event: str) -> str:
        """The shell line a harness runs for a hook event."""
        argv = self.client_argv("hook", event)
        return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)

    def lead_server(self) -> dict[str, Any]:
        """The ``mcpServers`` entry that is the harness's way to its lead: the bridge's client as a stdio MCP server, named `lead` (`SERVER`), with the
        two tools `ask` and `note` and no other. Claude Code and Pi read it from a file of this shape, Codex and OpenCode from their own settings."""
        command, *arguments = self.client_argv("mcp")
        return {"command": command, "args": arguments}

    def lead_servers(self, timeout_s: float) -> str:
        """The JSON file (``{"mcpServers": {"lead": ...}}``) of Claude Code; ``timeout_s`` is how long it waits for one call of the server's tools
        (its per-server ``timeout``, in milliseconds)."""
        return json.dumps({"mcpServers": {SERVER: {**self.lead_server(), "timeout": int(timeout_s * 1000)}}})

    def file(self, name: str) -> Path:
        """Where the rendered file ``name`` is, inside the agent home."""
        return self.home / name


@dataclass(frozen=True, slots=True)
class Rendering:
    """What a harness needs written before it starts: its command line (binary first) and its files by name inside the agent home. A file is written
    read-only and refused a write for the whole session."""

    argv: tuple[str, ...]
    files: Mapping[str, str] = field(default_factory=dict)
    serves: bool = False
    """Whether the harness runs a server of its own (OpenCode's), on `Context.server_socket` where there is one: the profile then lets the session
    serve on that socket's folder."""
    noted: Callable[[str], Mapping[str, str]] | None = None
    """The files to write again, given the sentence of what the box lacks that the harness's brief is to say, empty for a box that lacks nothing;
    asked once of every box. ``None`` where the harness has no brief."""


@dataclass(frozen=True, slots=True)
class Plan:
    """One launch, as a launcher gives it to the choke point."""

    harness: str
    binary: str
    project: str
    policy: coding_policy.Policy
    upstream: str
    lease: Lease
    key: str
    agent: str
    decide: Callable[[str], Decide]
    workspace: Callable[[str, Mapping[str, Any]], Any]
    render: Callable[[Context], Rendering]
    notice: Notice
    grants: tuple[Grant, ...] = ()
    conversation: str = ""
    extras: Mapping[str, str] = field(default_factory=dict)
    interactive: bool = False
    bounds: Bounds | None = None
    """What the session may take (`isolation.bounds`); ``None`` derives each from the machine at launch."""
    verbs: Mapping[str, session_verbs.Verb] = field(default_factory=lambda: session_verbs.LEAD)
    """The tools ``workspace`` answers, which are all the session bridge offers."""
    watch: prompt_watch.Watch | None = None
    """What compares the session's prompts (`ModelBridge`); a caller's own for a conversation that goes on from an earlier box."""
    driven_by: str = ""
    """Who drives the session where no person or session of this computer does (`Spec.driven_by`)."""


class Admission:
    """Which processes a launch's unix sockets answer, the session bridge's and its window's: the launch's own tree and no other. Before the
    harness exists that is what the launcher itself runs (the proof's probe, the preflight); from then on a process of the harness's tree
    (`sandbox.process_tree`, which follows every fork from the first instruction)."""

    def __init__(self) -> None:
        self.tree: process_tree.Tree | None = None
        self.launcher = os.getpid()
        self.box = ""
        """On Windows, the SID of the launch's box: a process is admitted when its token holds it, which the proof's and the preflight's do too."""

    def __call__(self, pid: int) -> bool:
        if self.box:
            return windows.holds(pid, self.box)
        if self.tree is not None:
            return process_tree.member(self.tree, pid)
        try:
            return pid == self.launcher or any(each.pid == self.launcher for each in psutil.Process(pid).parents())
        except psutil.Error:
            return False


@dataclass(slots=True)
class Parts:
    """What a launch has made so far, so that an abandoned one can undo it: the services started, the directories to remove, who the session bridge
    answers and what each publication said."""

    stack: list[Any] = field(default_factory=list)
    scratch: list[str] = field(default_factory=list)
    admission: Admission = field(default_factory=Admission)
    turns: list[Turn] = field(default_factory=list)
    watch: Watch | None = None


@dataclass(slots=True)
class Made:
    """What `prepare` made for one confinement: its profile and proof, the staged project, the services it started, the directories it must remove,
    and what each step took."""

    profile: Profile
    proof: Proof
    session: Session
    services: list[Any]
    scratch: list[str]
    admission: Admission
    home: Path
    config: Path
    argv: tuple[str, ...]
    timing: dict[str, float] = field(default_factory=dict)
    turns: list[Turn] = field(default_factory=list)
    """What each publication did, in order: one at every `Stop` event of the harness, and the last at the end of the session."""
    watch: Watch | None = None
    """The watcher of the session's resource bounds, where this platform has one."""
    lacks: str = ""
    """What the box lacks, in plain words (the project's environments and the preflight's findings); empty when nothing."""
    untested: str = ""
    """Why the preflight could not start the project's tests in the box; empty when it did, or had none to start."""


def install_tree(binary: str) -> str:
    """The files of the harness itself a session may read and run: the release directory of ``<release>/bin/<name>`` (Codex), else the one
    executable (Claude Code), and never a system tree."""
    real = Path(os.path.realpath(binary))
    release = real.parent.parent
    if real.parent.name == "bin" and str(release) not in SYSTEM_ROOTS and not str(release).startswith(("/usr/", "/System/")):
        return str(release)
    return str(real)


def _private(path: Path, mode: int) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(mode)
    return path


def _installed(agent_home: Path) -> None:
    """Links in the agent home to what this account installed under its own (`toolchain.installed`), so a program that looks under its home for
    its libraries, browsers or models finds in an open box what it finds outside it. Linux binds no part of the person's home."""
    if sys.platform != "darwin":
        return
    for place, real in toolchain.installed().items():
        link = agent_home / place
        _private(link.parent, 0o700)
        link.symlink_to(real, target_is_directory=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(stat.S_IRUSR)


def _events(name: str, fields: dict[str, object]) -> None:
    if HOOKS.events is not None:
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            HOOKS.events(name, fields)


class Confinement:
    """One confinement, proven. ``argv`` and ``env`` are exactly what runs and what it runs with; ``popen`` starts it. Close it, whatever happens."""

    def __init__(self, plan: Plan, made: Made, cwd: str) -> None:
        self.plan, self.made, self.cwd = plan, made, cwd
        self.profile, self.proof, self.session, self.argv = made.profile, made.proof, made.session, made.argv
        self.home, self.config, self.timing = made.home, made.config, made.timing
        self.env = dict(made.profile.policy.env)
        self.agent = plan.agent
        self._started: Started | None = None
        self.turn: Turn | None = None
        self.closed = False
        self.stall = max(made.proof.seconds, 1.0)
        """The seconds with no process ending that stop the end of the session's tree: what the proof's own run of the profile took."""

    def __enter__(self) -> Confinement:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @property
    def process(self) -> subprocess.Popen[bytes] | None:
        """The harness, once `popen` has started it."""
        return None if self._started is None else self._started.process

    def popen(self, *, stdin: Any = subprocess.DEVNULL, stdout: Any = subprocess.PIPE, stderr: Any = subprocess.PIPE) -> subprocess.Popen[bytes]:
        """Start the harness under the profile that was proved, followed from its first instruction, and attest the live process: the operating
        system's own report that it is inside the confinement it was started in (10.3). One harness runs in a confinement."""
        if self._started is not None or self.closed:
            raise RuntimeError("a confinement starts its harness once")
        self._started = spawn(self.argv, self.profile.policy, cwd=self.cwd, stdin=stdin, stdout=stdout, stderr=stderr)
        self.made.admission.tree = self._started.tree
        if self.made.watch is not None:
            self.made.watch.start(self._started.tree, self.stall)
        process = self._started.process
        box = self.profile.policy.identity
        deadline, seen = time.monotonic() + self.stall, attest(process.pid, box)
        while not seen.confined and process.poll() is None and time.monotonic() < deadline:
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=0.005)   # the harness may still be applying its profile: a look at the operating system again, not a wait for anyone
            seen = attest(process.pid, box)
        if not seen.confined and process.poll() is None:
            self._end()
            _events("isolation.attestation_failed", {"severity": "warning", "policy": "isolation", "digest": self.profile.digest})
            raise IsolationFailed("attestation", "I9", self.profile.digest, seen.fact)
        return process

    def run(self, stdin: IO[bytes] | None = None, out: IO[bytes] | None = None, err: IO[bytes] | None = None) -> int:
        """Start the harness and relay its output to ``out`` and ``err`` (this process's own, by default) and ``stdin`` to it; its exit status. The
        harness is given pipes and never this process's terminal."""
        out, err = out or sys.stdout.buffer, err or sys.stderr.buffer
        process = self.popen(stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL)

        def copy(source: IO[bytes], sink: IO[bytes]) -> None:
            for chunk in iter(lambda: source.read1(65536), b""):
                sink.write(chunk)
                sink.flush()

        pumps = [threading.Thread(target=copy, args=(process.stdout, out), daemon=True), threading.Thread(target=copy, args=(process.stderr, err), daemon=True)]
        if stdin is not None:
            def feed() -> None:
                """Hand this process's own standard input on while the harness runs, and stop when it has ended: a read that waits for a person
                is never left blocked at exit. Windows waits for no pipe or file, so there the read blocks and its thread is not waited for."""
                try:
                    while process.poll() is None:
                        if os.name == "nt" or select.select([stdin], [], [], 0.2)[0]:
                            chunk = os.read(stdin.fileno(), 65536)
                            if not chunk:
                                break
                            process.stdin.write(chunk)
                            process.stdin.flush()
                except (OSError, ValueError):
                    pass
                with contextlib.suppress(OSError, ValueError):
                    process.stdin.close()
            feeder = threading.Thread(target=feed, daemon=True)
            if os.name == "nt":
                feeder.start()
            else:
                pumps.append(feeder)
        for pump in pumps:
            pump.start()
        status = process.wait()
        for pump in pumps:
            pump.join(timeout=self.stall)
        return status or (1 if self.passed() else 0)

    def passed(self) -> str:
        """The resource bound that ended the session, in the parent's words, after a look now; empty while none was passed."""
        return "" if self.made.watch is None else self.made.watch.check()

    def said(self) -> list[str]:
        """What the box lacked, then the words of every publication of this session that had something to say (what was applied, what was
        refused and where the patch is), in order: the lines a launch ends with."""
        return [each for each in (self.made.lacks, *(turn.text for turn in self.made.turns)) if each]

    @property
    def untested(self) -> str:
        """Why the preflight could not start the project's tests in the box; empty otherwise."""
        return self.made.untested

    def published(self) -> Published:
        """What every publication of this session came to, as data: no caller reads it from `said`."""
        return tally(self.made.turns)

    def waiting_for_model(self) -> bool:
        """Whether a request of the harness is with the model server now."""
        return any(each.busy() for each in self.made.services if isinstance(each, ModelBridge))

    def model_look(self) -> prompt_watch.Look:
        """What the model bridge knows now of the harness's requests (`ModelBridge.look`)."""
        found = next((each for each in self.made.services if isinstance(each, ModelBridge)), None)
        return prompt_watch.Look() if found is None else found.look()

    def end_processes(self) -> None:
        """End every process of the session's tree, so none that outlived the harness holds its pipes; nothing is published."""
        if self._started is not None and self._started.tree is not None:
            self._end()

    def _end(self) -> process_tree.Ended:
        started = self._started
        if started is None:
            return process_tree.Ended()
        return process_tree.end(started.tree, stalled=self.stall)

    def close(self, *, publish: bool = True, keep_patch: bool = False) -> Turn:
        """End every process of the session, publish the last turn (the checks decide, not the exit status), stop the services and remove what the
        launch made. With ``publish`` false (the session is stopped by the one that started it, or it failed) nothing more is published: the stage's
        unpublished work is dropped with the stage, after it is kept as a patch when ``keep_patch`` says so. A session that passed a resource bound
        publishes nothing more and keeps the patch, whatever the caller asked. Safe to call twice; the first call decides."""
        if self.closed:
            return self.turn or Turn()
        self.closed = True
        started = self._started
        try:
            tree = started.tree if started else None
            passed = ""
            if self.made.watch is not None:
                self.end_processes()   # the last look is taken once nothing writes any more, and before anything is published
                passed = self.made.watch.stop()
            if passed:
                publish, keep_patch = False, True
            self.turn = (self.session.finish(tree, stalled=self.stall, ended=None if started else process_tree.Ended()) if publish
                         else self.session.discard(tree, stalled=self.stall, keep_patch=keep_patch, ended_by=passed))
            self.made.turns.append(self.turn)
        finally:
            if started is not None:
                started.release()
            for service in self.made.services:
                with contextlib.suppress(OSError, RuntimeError, ValueError):
                    service.stop()
            _removed(self.made.scratch)
            if self.profile.policy.closed:
                windows_container.delete(self.profile.policy.identity)
            activity.record("isolation.launch", subject=self.plan.agent, outcome="ended",
                            meta={"digest": self.profile.digest, "applied": len(self.turn.applied) if self.turn else 0,
                                  "refused": len(self.turn.refused) if self.turn else 0})
        return self.turn


def _services(plan: Plan, session: Session, parts: Parts) -> tuple[ModelBridge, SessionBridge]:
    """Start the model bridge and the session bridge. A service that cannot start refuses the launch."""
    model = ModelBridge(plan.upstream, plan.lease, key=plan.key, events=_events)
    model.watch = plan.watch or model.watch
    model.start()
    parts.stack.append(model)

    def decide(event: str, payload: dict[str, Any]) -> dict[str, Any]:
        """A `stop` event is the end of a turn: the parent publishes what verified before the hook answers, unless the session passed a resource
        bound, which publishes nothing more."""
        if event == "stop" and not (parts.watch is not None and parts.watch.check()):
            parts.turns.append(session.publish_turn())
        return answer(event, payload)

    answer = plan.decide(str(session.stage.physical))
    root = ""
    if sys.platform != "win32":
        root = tempfile.mkdtemp(prefix="pp-", dir="/tmp")
        parts.scratch.append(root)
    tests = None
    if _runs_tests_outside(plan):   # a session that edits has its test commands run outside the box, on a copy of its stage (`isolation.test_run`)
        tests = test_run.Runs(str(session.stage.physical), reads=(*session.reads, *granted_reads(plan.grants)))   # what its box reads
        parts.stack.append(tests)
    bridge = SessionBridge(Handlers(decide, plan.workspace, activity.record, _events, plan.verbs, tests), Terms(plan.lease.window), root=root,
                           box=parts.admission.box, admit=parts.admission)
    bridge.start()
    parts.stack.append(bridge)
    return model, bridge


def _runs_tests_outside(plan: Plan) -> bool:
    """Whether the launcher runs the session's test commands outside its box. A Windows box runs them itself: it refuses them no network."""
    return plan.policy.writable and sys.platform != "win32"


def _removed(scratch: list[str]) -> None:
    """Remove the launch's own folders."""
    for path in scratch:
        folders.remove_tree(path)


def _new_box(closed: bool) -> str:
    """The identity of this launch's Windows box (the AppContainer of a ``closed`` one), with Poolhouse's state sealed from every box first
    (`windows.seal`); empty elsewhere."""
    if sys.platform != "win32":
        return ""
    windows.seal(state_home.home())   # an open box reads what the account reads, and must not read Poolhouse's keys
    return windows_container.create() if closed else windows.new_sid()


def _agent_home(scratch: list[str]) -> Path:
    """The private home of one session, removed when the launch ends; on Windows one of this account alone, with the folders that stand for the
    account's application data."""
    if sys.platform != "win32":
        made = Path(os.path.realpath(tempfile.mkdtemp(prefix="poolhouse-home-")))
        scratch.append(str(made))
        return made
    made = source_snapshot.private_namespace(None, "poolhouse-home-")
    scratch.append(str(made))
    for part in ("Roaming", "Local"):
        (made / "AppData" / part).mkdir(parents=True)
    return made


def _abandon(session: Session, stack: list[Any], scratch: list[str]) -> None:
    """Undo a launch that did not reach a proved confinement: the services stop, the stage goes, the directories are removed."""
    for service in stack:
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            service.stop()
    with contextlib.suppress(Exception):
        session.finish(None, stalled=1.0, ended=process_tree.Ended())
    _removed(scratch)


def _server_folder(parts: Parts) -> str:
    """A short private folder for the socket of a harness's own server (a Unix socket's path has a small limit), removed when the launch ends; ''
    on a system whose box has a loopback of its own."""
    if sys.platform != "darwin":
        return ""
    root = os.path.realpath(tempfile.mkdtemp(prefix="pp-", dir="/tmp"))
    parts.scratch.append(root)
    return root


def _temporary(parts: Parts) -> str:
    """The session's own temporary folder, its ``TMPDIR``, removed when the launch ends: a short one in the shared temporary folder, where the
    path of a socket made in it fits (the agent home's is longer than a socket's may be). Empty on a system whose box has a temporary folder of
    its own (Linux)."""
    if sys.platform != "darwin":
        return ""
    root = os.path.realpath(tempfile.mkdtemp(prefix="pb-", dir=toolchain.TEMPORARY))
    parts.scratch.append(root)
    return root


def _withheld(upstream: str) -> tuple[int, ...]:
    """The loopback ports a box that reaches its loopback is still refused: the model server it is served by (reached through the bridge alone,
    I6) and every other model server Poolhouse recorded on this machine."""
    return tuple(sorted({each for each in (urlsplit(upstream).port, *leases.recorded_servers()) if each}))


def _window(plan: Plan, parts: Parts, taken: tuple[int, ...]) -> PortBridge | None:
    """The window of loopback ports of an editing session on macOS, served until the launch ends; None for a session that only reads, on another
    system, and where none could be opened (a program that serves on loopback is then refused, as the box refuses every bind)."""
    if sys.platform != "darwin" or not plan.policy.writable:
        return None
    root = tempfile.mkdtemp(prefix="pp-", dir="/tmp")
    parts.scratch.append(root)
    avoid = (*taken, urlsplit(plan.upstream).port or 0, *leases.recorded_servers())
    bridge = PortBridge(root, state_home.state("isolation") / "ports", avoid, admit=parts.admission)
    try:
        bridge.start()
    except OSError as why:
        _events("isolation.no_loopback_window", {"severity": "warning", "policy": "isolation", "reason": type(why).__name__})
        return None
    parts.stack.append(bridge)
    return bridge


def _window_shim(agent_home: Path) -> tuple[str, ...]:
    """Write the module that keeps a Python of the box to its window of ports; the folder its import path is given."""
    _write(agent_home / "lib" / "sitecustomize.py", Path(loopback_window.__file__).read_text(encoding="utf-8"))
    return (str(agent_home / "lib"),)


def _rendered(agent_home: Path, files: Mapping[str, str]) -> list[str]:
    """Write the harness's rendered ``files`` into the agent home, read-only; their paths."""
    for name, text in files.items():
        _write(agent_home / name, text)
    return [str(agent_home / name) for name in files]


def prepare(plan: Plan) -> Confinement:
    """The one door to a harness: stage the project, start the bridges, write the harness's files, build the profile and prove it. Raises
    `IsolationRefused` before anything is made when this computer cannot confine, and `IsolationFailed` when the proof finds the confinement open;
    in both the harness does not exist."""
    began = time.monotonic()
    require_capable(Spec(plan.harness, "", "", "", 0, project=plan.project, interactive=plan.interactive, driven_by=plan.driven_by))
    session = Session.begin(Launch(plan.project, str(state_home.state("isolation")), plan.agent, plan.notice, plan.conversation))
    parts = Parts()
    closed = bool(plan.driven_by) and sys.platform == "win32"   # a launch nobody here drives: its box reads and reaches only what it is given
    box, stack, scratch = "", parts.stack, parts.scratch
    staged = time.monotonic()
    proved: Proof | None = None
    lacks = ""
    try:
        parts.admission.box = box = _new_box(closed)
        agent_home = _agent_home(scratch)
        for name in ("bin", "tmp", HARNESS_DIRECTORIES[plan.harness]):
            _private(agent_home / name, 0o700)
        _installed(agent_home)
        model, bridge = _services(plan, session, parts)
        client = agent_home / "bin" / CLIENT
        _write(client, Path(client_module.__file__).read_text(encoding="utf-8"))
        stage = str(session.stage.physical)
        server = _server_folder(parts)
        temp = _temporary(parts)
        view = closed_box.view(closed, parts, (plan.binary, install_tree(plan.binary)), model.port, (stage, agent_home))
        context = Context(view.home, view.home / HARNESS_DIRECTORIES[plan.harness], view.seen(stage), view.python, view.seen(str(client)),
                          bridge.path, os.getpid(), f"http://127.0.0.1:{view.port}", plan.lease.alias, plan.lease.window, model.token,
                          f"{server}/server" if server else "", temp, closed)
        rendering = plan.render(context)
        window = _window(plan, parts, (model.port,))
        shims = view.shims if window is None else _window_shim(agent_home)
        argv = (view.program(rendering.argv[0]), *rendering.argv[1:])
        frozen = [str(client), str(agent_home / "bin"), *((str(agent_home / "lib"),) if shims else ()), *_rendered(agent_home, rendering.files)]
        spec = Spec(plan.harness, stage, str(agent_home), view.install, view.port, bridge.path, 0, session.patches, plan.project,
                    plan.policy, plan.interactive, tuple(frozen), server if rendering.serves else "", session.reads,
                    tuple(window.ports) if window else (), window.path if window else "", temp, _withheld(plan.upstream), box,
                    closed, view.mirrored, view.git, view.node, view.helper, view.seen(stage) if closed else "")
        env = environment(Inputs(plan.harness, str(view.home), search_path(spec, plan.grants), context.base_url, model.token, plan.lease.alias,
                                 plan.lease.window, plan.interactive, {}, plan.extras, (*shims, *(view.seen(each) for each in session.sources)),
                                 window.setting if window else "", temp,
                                 json.dumps(context.client_argv("test")) if _runs_tests_outside(plan) else ""))
        bounds = plan.bounds or derive(stage)
        parts.watch = None if bounds is None else Watch(bounds, (stage, str(agent_home), *([temp] if temp else [])))
        profile = build(spec, plan.grants, env, None if bounds is None else bounds.limits())
        granted = toolchain.runnable(grant.subject for grant in plan.grants if grant.kind == "toolchain")
        reached = Services(view.port, bridge.path, granted, (model.port, *_withheld(plan.upstream)) if closed else ())
        proved = (proof_windows.run if box else run_proof)(profile, reached)
        found = preflight.run(profile, history.committed(session.root))
        untraced = ("The proof could not measure whether the box stops a process of yours tracing another: this computer lets one do that with no box "
                    "too (debugging is enabled), and Poolhouse adds no protection against it.") if "P11" in proved.unchecked else ""
        if lacks := " ".join(each for each in (session.note(), found.words(), untraced) if each):
            # said at once to the launching session, then in the brief (before the harness reads its files) and in the result
            session.reports.send([Refusal("(preflight)", "preflight")], f"{HEAD} {lacks}")
        for name, text in (rendering.noted(lacks) if rendering.noted else {}).items():   # asked of every box, one that lacks nothing too
            (agent_home / name).chmod(stat.S_IRUSR | stat.S_IWUSR)
            _write(agent_home / name, text)
    finally:
        if proved is None:
            _abandon(session, stack, scratch)
            if closed:
                windows_container.delete(box)
    activity.record("isolation.launch", subject=plan.agent, outcome="proved",
                    meta={"digest": profile.digest, "proof_seconds": proved.seconds, "not_checked": list(proved.unchecked),
                          "uncovered": sorted(uncovered(sys.platform, closed)), "grants": [grant.fingerprint for grant in plan.grants]})
    timing = {"stage": round(staged - began, 3), "proof": proved.seconds, "prepare": round(time.monotonic() - began, 3)}
    return Confinement(plan, Made(profile, proved, session, stack, scratch, parts.admission, agent_home, context.config, argv, timing, parts.turns,
                                  parts.watch, lacks, found.untested), profile.start or stage)
