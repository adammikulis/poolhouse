"""Background jobs of kind test: jobs of kind `test` in the one job store, with their owner, key and root beside the job."""

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import shutil
import signal
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

import testreuse_store as storage
import testscope

from poolhouse import files, jobs as runner, lock

KIND = "test"
SIDECAR = "test.json"
"""What the farm keeps of a job beside ``job.json``: ``scope`` (the project), ``owner``, ``root``, ``key``, ``task``, ``followers``, ``runner``
(the process that was started for it), ``stopping`` (a stop its runner has not yet honoured) and ``status`` (how it ended and what it measured)."""
PRIVATE_FILE = "secret"
"""The job's secret, a file of its own (mode 0600) beside the job; it is in no record, log or argument."""
KEEP_S = 3 * 86400.0
POLL_S = 0.4
WATCH_S = 1.0
HEARTBEAT_S = 30.0
"""Seconds a followed job's log may stay silent before the follower says the job is still queued or running: a program that runs the follower
and ends a command that prints nothing (an agent's shell) must hear that the wait goes on."""
ENDS_S = 60.0
STOP_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name))
"""The signals that end a run: SIGTERM and SIGHUP on POSIX; SIGTERM and SIGBREAK (Ctrl+Break, a closing console) on Windows."""
RESEND_S = 10.0
"""How long a job recorded ``stopping`` is left to its stop before another stop is asked of its runner again."""
CANCEL_REQUESTED = threading.Event()
LIVE = ("queued", "running", "stopping")
TERMINAL = ("done", "failed", "stopped")
STARTS_S = 5.0
"""How long a job whose runner has not recorded its run may be without a live runner before it is reported failed."""


def check_stopped() -> None:
    if CANCEL_REQUESTED.is_set():
        raise KeyboardInterrupt


def valid_owner(owner: object) -> bool:
    """Whether a job has a workspace session or a local process record."""
    if not isinstance(owner, dict):
        return False
    if owner.get("source") == "local-process":
        return (owner.get("id") == "" and type(owner.get("pid")) is int and owner["pid"] > 0
                and type(owner.get("started")) in (int, float) and math.isfinite(owner["started"])
                and owner["started"] >= 0)
    return isinstance(owner.get("id"), str) and bool(owner["id"])
FULL_TIERS = ("fast", "full", "slow", "all", "quick", "gate")


class Refused(Exception):
    """A request the job table will not take."""


class Busy(Refused):
    """A whole-tier job is requested while another is live."""


def is_full(argv: list[str], root: Path) -> bool:
    """Whether a job runs a whole tier: a tier name with no test path in its arguments."""
    return bool(argv) and argv[0] in FULL_TIERS and not any(
        not a.startswith("-") and (root / a.split("::")[0]).exists() for a in argv[1:])


def node_id(classname: str, name: str, root: Path) -> str:
    """The pytest node id of a junit test case: file, then any classes, then the test name."""
    parts = classname.split(".")
    for size in range(len(parts), 0, -1):
        path = "/".join(parts[:size]) + ".py"
        if (root / path).is_file():
            return "::".join([path, *parts[size:], name])
    return "::".join([classname.replace(".", "/") + ".py", name])


def interrupt(*_: object) -> None:
    """Turn a stop signal into a KeyboardInterrupt in the waiting code."""
    raise KeyboardInterrupt


@contextlib.contextmanager
def stop_as_interrupt() -> Iterator[None]:
    """Within the block, SIGTERM and SIGHUP raise KeyboardInterrupt; the handlers are restored after."""
    previous = [(number, signal.signal(number, interrupt)) for number in STOP_SIGNALS]
    try:
        yield
    finally:
        for number, handler in previous:
            signal.signal(number, handler)


def follower() -> dict:
    """This process as the follower of a foreground job."""
    return {"pid": os.getpid(), "started": storage.process_start(os.getpid())}


class JobControl:
    """Watch the cancellation record for one running job."""

    def __init__(self, jobs: Jobs, job: str) -> None:
        self.done = threading.Event()

        def watch() -> None:
            while not self.done.wait(0.1):
                if jobs.read(job).get("state") == "stopping" and not self.done.is_set():
                    CANCEL_REQUESTED.set()
                    return

        self.thread = threading.Thread(target=watch, daemon=True)
        self.thread.start()

    def close(self) -> None:
        """Stop the watcher and wait for its exit."""
        self.done.set()
        self.thread.join()


class Jobs:
    """The jobs of kind test of one project (``scope``) in the job store under ``folder``, the store every other kind of job is in too.

    A job is a `poolhouse.jobs.Job` of kind `test` (its argv, as ``job.json``) with one run; what the farm adds (`SIDECAR`) is the
    project it belongs to, its owner, key and root, its followers and a cancel that is under way. A job ends ``done`` when the tests
    passed, ``failed`` when they did not or its runner went, and ``stopped`` when it was asked to stop.
    """

    def __init__(self, scope: str, folder: Path | None = None) -> None:
        self.scope = scope
        self.folder = folder or runner.home_dir()

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the project's lock on its jobs of kind test."""
        with lock.held(self.folder / f"test-{self.scope}.lock"):
            yield

    def path(self, job: str) -> Path:
        """The directory of ``job``."""
        if not job.replace("-", "").isalnum():
            raise Refused(f"no job {job!r}")
        return self.folder / job

    def item(self, job: str) -> runner.Job | None:
        """The job of this project, or None when there is none of that id here: a job of another kind or of another project, and a job
        of kind test whose farm record names no project, is nobody's to read, stop or write into."""
        try:
            found = runner.load(self.path(job).name, home=self.folder)
        except FileNotFoundError:
            return None
        return found if found.kind == KIND and self.owns(job) else None

    def owns(self, job: str) -> bool:
        """Whether the farm's record beside the job names this project."""
        side = self.side(job)
        return isinstance(side, dict) and side.get("scope") == self.scope

    def side(self, job: str) -> object:
        """What the farm keeps of the job: ``{}`` when absent, and ``{}`` with a line on stderr when the file is there and unreadable.
        Any other JSON is returned as it is, so a caller can fail closed on a record that is not an object."""
        try:
            with files.reading(self.path(job) / SIDECAR) as handle:
                return json.load(handle)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            print(f"test: job {job}: {SIDECAR} is unreadable ({type(error).__name__}); it is treated as missing", file=sys.stderr)
            return {}

    def details(self, job: str) -> dict:
        """`side` when it is an object that names this project, else ``{}``."""
        found = self.side(job)
        return found if isinstance(found, dict) and found.get("scope") == self.scope else {}

    def keep(self, job: str, side: object) -> None:
        """Replace what the farm keeps of the job."""
        storage.write_atomic(self.path(job) / SIDECAR, json.dumps(side))

    def update(self, job: str, **fields: object) -> None:
        """Set ``fields`` in what the farm keeps of the job, under the lock."""
        with self.locked():
            if self.item(job) is None:
                raise Refused(f"no job {job}")
            self.keep(job, {**self.details(job), **fields})

    def note(self, job: str, **fields: object) -> None:
        """Add ``fields`` to the job's status (what it measured, how it ended), under the lock."""
        with self.locked():
            if self.item(job) is None:
                raise Refused(f"no job {job}")
            side = self.details(job)
            self.keep(job, {**side, "status": {**(side.get("status") if isinstance(side.get("status"), dict) else {}), **fields}})

    def spec(self, job: str) -> dict:
        """The job as it was requested: ``id``, ``argv``, ``owner``, ``root``, ``created``, ``key`` and ``task``; ``{}`` when there is none."""
        item, side = self.item(job), self.side(job)
        if item is None or not isinstance(side, dict):
            return {}
        return {**{k: v for k, v in side.items() if k not in ("scope", "followers", "runner", "stopping", "status")},
                "id": job, "argv": list(item.argv)}

    def ids(self) -> list[str]:
        """Every job id of this project, oldest first."""
        return sorted(item.id for item in runner.of_kind(KIND, home=self.folder) if self.owns(item.id))

    def read(self, job: str) -> dict:
        """The job's status: its state (`LIVE` or `TERMINAL`), the process it runs in and what its record holds; ``{}`` when there is no job."""
        item = self.item(job)
        if item is None:
            return {}
        side = self.details(job)
        status = side.get("status") if isinstance(side.get("status"), dict) else {}
        run, stopping = runner.latest(item), side.get("stopping")
        if run is not None and run.outcome:
            return {**status, "state": run.outcome, "pid": run.pid, "started": run.process_started}
        started = side.get("runner") if isinstance(side.get("runner"), dict) else {}
        found = {"pid": run.pid, "started": run.process_started} if run else {"pid": started.get("pid", 0), "started": started.get("started", 0)}
        if isinstance(stopping, dict):
            return {**status, **found, "state": "stopping", "at": stopping.get("at", status.get("at", 0)), "was": stopping.get("was")}
        return {**status, **found, "state": "running" if run else "queued"}

    def state(self, job: str) -> dict:
        """The job's status with a dead runner reported as failed."""
        status = self.read(job)
        if status.get("state") in LIVE and self.gone(job, status):
            # A stop asked of a runner that is gone is as good as confirmed: nobody is left to confirm it.
            self.end(job, {"state": TERMINAL[-1] if status["state"] == LIVE[-1] else "failed", "detail": "the runner process is gone"})
            status = self.read(job)
        return status

    def gone(self, job: str, status: dict) -> bool:
        """Whether the process the job runs in has ended; a job that has none yet is given `STARTS_S` to have one."""
        pid = int(status.get("pid") or 0)
        if storage.alive(pid, float(status.get("started") or 0)):
            return False
        return bool(pid) or time.time() - self.born(job) > STARTS_S

    def born(self, job: str) -> float:
        """When the job was recorded, in seconds since the epoch; the time ``job.json`` gives when the farm's own record has none."""
        made = self.details(job).get("created")
        if isinstance(made, (int, float)):
            return float(made)
        item = self.item(job)
        try:
            return time.mktime(time.strptime(item.created, "%Y-%m-%dT%H:%M:%S")) if item else 0.0
        except ValueError:
            return 0.0

    def live_full(self) -> list[str]:
        """Ids of unfinished jobs that run a whole tier."""
        held = []
        for job in self.ids():
            if self.state(job).get("state") not in ("queued", "running"):
                continue
            if (item := self.item(job)) is None:
                continue    # another run's prune took it meanwhile
            directory, argv = self.details(job).get("root"), list(item.argv)
            valid = (isinstance(directory, str) and Path(directory).is_absolute()
                     and Path(directory).is_dir() and bool(argv) and all(argument for argument in argv))
            if not valid or is_full(argv, Path(directory)):
                held.append(job)
        return held

    def prune(self) -> None:
        """Remove finished jobs older than three days."""
        for job in self.ids():
            status = self.state(job)
            if status.get("state") in TERMINAL and time.time() - status.get("finished", time.time()) > KEEP_S:
                shutil.rmtree(self.path(job), ignore_errors=True)    # another run's prune may have taken it already

    def submit(self, argv: list[str], owner: dict, root: Path, script: Path, extra: dict) -> str:
        """Record a job and start its detached runner; returns the id."""
        return self.start(argv, owner, root, script, extra)[0]

    def start(self, argv: list[str], owner: dict, root: Path, script: Path, extra: dict) -> tuple[str, bool]:
        """Record a job and start its detached runner, or join the queued or running job that has the same ``extra['key']``; the id and whether it joined.

        A whole-tier job (``extra['exclusive']``, true unless given) is refused while another whole-tier job is live; the check and the
        record are made under one lock. A foreground run is not exclusive and queues in the broker. A ``extra['follower']`` (the process
        that shows the job's output) is counted, and the job is stopped by its runner once its last follower has gone.
        An agent's whole-suite run, one naming every test file, and a run with no valid owner record are refused before anything is recorded.
        """
        key, follower = extra.get("key"), extra.get("follower")
        extra = {k: v for k, v in extra.items() if k not in ("key", "follower")}
        if refusal := testscope.tier_refusal(argv[0], argv[1:], root) if argv else "":
            raise Refused(refusal)
        if not valid_owner(owner):
            raise Refused("this run has no valid local or workspace owner record, so it is not queued")
        self.prune()
        job = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        with self.locked():
            if key and key.get("tree") and (joined := self.matching(key)):
                if follower:
                    self.keep(joined, {**self.details(joined), "followers": [*self.followers(joined), follower]})
                return joined, True
            held = self.live_full() if extra.get("exclusive", True) and is_full(argv, root) else []
            if held:
                owner_of = self.details(held[0]).get("owner")
                identity = owner_of.get("id") if isinstance(owner_of, dict) else None
                who = identity if isinstance(identity, str) and identity else "unknown"
                raise Busy(f"job {held[0]} ({who}) already runs a whole tier; wait for it or cancel it")
            self.record(job, argv, owner, root, {**extra, **({"key": key} if key else {}), **({"followers": [follower]} if follower else {})})
        child = runner.launch([sys.executable, str(script), "_job", job, *self.passthrough(extra)], log=self.path(job) / "log",
                              cwd=str(root), env={**os.environ, "DEV_TEST_ID": job})
        with self.locked():
            if "runner" not in self.details(job):
                self.keep(job, {**self.details(job), "runner": {"pid": child.pid, "started": storage.process_start(child.pid)}})
        return job, False

    def record(self, job: str, argv: list[str], owner: dict, root: Path, extra: dict) -> None:
        """Store the job: ``job.json`` as every job has it, what the farm keeps of it, and its secret in a file of its own."""
        runner.save(runner.Job(kind=KIND, argv=tuple(argv), requester=str(owner.get("id") or ""), id=job, home=self.folder))
        now = time.time()
        self.keep(job, {**extra, "scope": self.scope, "owner": owner, "root": str(root.resolve()), "created": now, "status": {"at": now}})
        with os.fdopen(os.open(self.path(job) / PRIVATE_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
            handle.write(secrets.token_hex(16))

    def matching(self, key: dict) -> str:
        """The id of a queued or running job whose key is ``key``, or an empty string."""
        for job in self.ids():
            if self.details(job).get("key") == key and self.state(job).get("state") in ("queued", "running"):
                return job
        return ""

    def followers(self, job: str) -> list[dict]:
        """The processes that are showing the job's output and are still running."""
        found = self.details(job).get("followers")
        return [f for f in (found if isinstance(found, list) else []) if storage.alive(int(f.get("pid", 0)), float(f.get("started", 0)))]

    def candidates(self, argv: list[str]) -> list[str]:
        """Ids of queued or running jobs with these arguments, whose tree may be the same."""
        return [job for job in self.ids() if self.state(job).get("state") in ("queued", "running") and self.spec(job).get("argv") == argv]

    def record_tree(self, job: str, tree: str) -> None:
        """Record the tree the job runs in as part of its key, so a run with the same arguments and tree can join it."""
        with self.locked():
            side = self.details(job)
            if tree and isinstance(side.get("key"), dict):
                self.keep(job, {**side, "key": {**side["key"], "tree": tree}})

    def mark_running(self, job: str, pid: int) -> bool:
        """Record that the job's runner, process ``pid``, has started its run, keeping a ``stopping`` mark that arrived first.
        False, and nothing recorded, when the job has ended already (a stop or the queue doctor came first): it is not run."""
        with self.locked():
            item = self.item(job)
            if item is None:
                raise Refused(f"no job {job}")
            if (last := runner.latest(item)) is not None and last.outcome:
                return False
            side = self.details(job)
            status = side.get("status") if isinstance(side.get("status"), dict) else {}
            self.keep(job, {**side, "status": {**status, "at": time.time()}})
            runner.begin(item, pid=pid, log=str(self.path(job) / "log"))
        return True

    @staticmethod
    def passthrough(extra: dict) -> list[str]:
        """Arguments the detached runner needs besides its environment."""
        return [x for k in ("task",) if extra.get(k) for x in (f"--{k}", extra[k])]

    def wait(self, job: str, timeout: float, tail: bool = False, beats: bool = False) -> dict:
        """Block until the job ends or ``timeout`` seconds pass; optionally copy its log to stdout (``tail``). A caller that prints (``tail`` or ``beats``)
        says every `HEARTBEAT_S` of silence that the job goes on."""
        began = spoke = time.monotonic()
        deadline, sent = began + timeout, 0
        while True:
            status = self.state(job)
            if tail:
                before, sent = sent, self.copy_log(job, sent)
                if sent != before:
                    spoke = time.monotonic()
            if (tail or beats) and time.monotonic() - spoke >= HEARTBEAT_S and status.get("state") not in TERMINAL:
                print(f"test: job {job} is still {status.get('state', 'running')} after {time.monotonic() - began:.0f}s", flush=True)
                spoke = time.monotonic()
            if status.get("state") in TERMINAL or time.monotonic() >= deadline:
                return status
            time.sleep(POLL_S)

    def copy_log(self, job: str, offset: int) -> int:
        """Write the job's log from ``offset`` to stdout and return the new offset."""
        if self.item(job) is None:
            return offset
        try:
            data = (self.path(job) / "log").read_bytes()
        except OSError:
            return offset
        sys.stdout.write(data[offset:].decode("utf-8", errors="replace"))
        sys.stdout.flush()
        return len(data)

    def follow(self, argv: list[str], owner: dict, root: Path, script: Path, extra: dict) -> int:
        """Run ``argv`` as a job, show its log until it ends and return its exit status.

        A run with the same arguments and tree as a queued or running job follows that job and says so. A SIGTERM, SIGHUP or Ctrl-C leaves
        the job running while another run follows it, and otherwise cancels it and waits for its runner to end; the status is then 130.
        A run that joined a job is told, with status 4, when the job's tree is not the tree it joined.
        """
        job, key = "", extra.get("key") or {}
        with stop_as_interrupt():
            try:
                job, joined = self.start(argv, owner, root, script, {**extra, "exclusive": False, "follower": follower()})
                if joined:
                    print(f"test: following job {job}, same tree and selectors", flush=True)
                status = self.wait(job, float("inf"), tail=True)
            except KeyboardInterrupt:
                if job:
                    print(f"\n{self.cancel(job, owner.get('id', ''), leaving=os.getpid())}", flush=True)
                return 130
        if joined and status.get("state") == "done" and status.get("exit") == 0 and status.get("tree") != key.get("tree"):
            print("test: the job's checkout changed after this run joined it; its pass does not describe this run's tree", file=sys.stderr)
            return 4
        return int(status.get("exit", 1))

    def watch_control(self, job: str) -> JobControl:
        """Watch this job's cancellation request."""
        CANCEL_REQUESTED.clear()
        return JobControl(self, job)

    def finish(self, job: str, status: dict) -> None:
        """Record how the job ended, under the lock: ``status['state']`` is ``done``, ``failed`` or ``stopped`` and the rest
        (``exit``, ``tree``, ``summary``) is kept with the job."""
        with self.locked():
            self.end(job, status)

    def end(self, job: str, status: dict) -> None:
        """End the job's run (beginning one for a job whose runner never did) as its status says; a run that has ended stays as it ended."""
        item = self.item(job)
        if item is None:
            return
        side = self.details(job)
        kept = {**(side.get("status") if isinstance(side.get("status"), dict) else {}),
                **{k: v for k, v in status.items() if k != "state"}}
        kept.setdefault("finished", time.time())
        self.keep(job, {**{k: v for k, v in side.items() if k != "stopping"}, "status": kept})
        run = runner.latest(item) or runner.begin(item, log=str(self.path(job) / "log"))
        code = kept.get("exit")
        if status["state"] == "stopped":
            outcome, reason = "stopped", "asked to stop"
        elif status["state"] == "done" and code in (0, None):
            outcome, reason = "done", ""
        else:
            outcome, reason = "failed", f"exit {code}" if code is not None else str(kept.get("detail") or "failed")
        with contextlib.suppress(ValueError):
            runner.finish(run, outcome, reason)

    def watch_follower(self, job: str) -> None:
        """Request cancellation when the last follower leaves."""
        if not self.followers(job):
            return

        def watch() -> None:
            while self.followers(job):
                time.sleep(WATCH_S)
            with self.locked():
                status = self.read(job)
                if status.get("state") in ("queued", "running"):
                    self.keep(job, {**self.details(job), "stopping": {"at": time.time(), "was": status["state"]}})
            with contextlib.suppress(OSError), (self.path(job) / "log").open("a", encoding="utf-8") as log:
                log.write("test: stopped because the run that was following it ended\n")

        threading.Thread(target=watch, daemon=True).start()

    def cancel(self, job: str, who: str, leaving: int = 0) -> str:
        """Request cancellation from the owner of this job and wait for its result."""
        if not self.spec(job):
            raise Refused(f"no job {job}")
        with self.locked():
            before = self.state(job)
            if before.get("state") in TERMINAL:
                return f"job {job} already {before['state']}"
            was = before["state"]
            if was == "stopping":
                if time.time() - float(before.get("at", 0)) <= RESEND_S:
                    return f"job {job} is already being stopped"
                was = before.get("was") or "running"
            side = self.details(job)
            if leaving:
                left = [f for f in self.followers(job) if f.get("pid") != leaving]
                self.keep(job, {**side, "followers": left})
                if left:
                    return f"left job {job} running for {len(left)} other follower(s)"
                side = self.details(job)
            self.keep(job, {**side, "stopping": {"at": time.time(), "was": was}})
        with (self.path(job) / "log").open("a", encoding="utf-8") as log:
            log.write(f"test: stopped by {who or 'a caller with no workspace identity'} running in {Path.cwd()}\n")
        status = self.wait_stopped(job)
        if status.get("state") == "stopped":
            return f"job {job} stopped"
        return f"job {job} already {status.get('state', 'ended')}"

    def wait_stopped(self, job: str) -> dict:
        """Wait for the owner to confirm its cancellation."""
        status = self.wait(job, ENDS_S)
        if status.get("state") not in TERMINAL:
            raise OSError(f"job {job}: the owner did not finish stopping")
        return status

    def result(self, job: str, root: Path) -> dict:
        """The job's status, summary, failing node ids and junit files."""
        if self.item(job) is None:
            raise Refused(f"no job {job}")
        status = self.state(job)
        junits = sorted(self.path(job).glob("junit-*.xml"))
        failing = []
        for junit in junits:
            for case in ET.parse(junit).getroot().iter("testcase"):  # noqa: S314 - written by pytest
                if any(child.tag in ("failure", "error") for child in case):
                    failing.append(node_id(case.get("classname", ""), case.get("name", ""), root))
        return {**status, "failing": failing, "junit": [str(j) for j in junits]}
