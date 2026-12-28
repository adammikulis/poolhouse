"""A node supervisor older than the selected runtime hands its node to a successor that runs it: real supervisors, real runtimes
(each a venv holding its own copy of the package) and real nodes. A part that has to be slow or broken is made so by a hook in one
runtime's own site-packages; nothing in this process is replaced."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import uuid
from pathlib import Path

import psutil
import pytest
from node_kit import runner_binary
from test_runtime_trust import commit, git

from poolhouse import (
    build_update,
    node_binary,
    node_launch,
    node_supervise,
    runtime,
    runtime_store,
    worktreerules,
)
from poolhouse.lock import only_one
from poolhouse.node_health import node_health
from poolhouse.platform import is_windows

ROOT = Path(__file__).resolve().parent.parent
pytestmark = [pytest.mark.slow, pytest.mark.timeout(400)]
ARGS = ["--arg=--presence", "--arg=auto"]
QUIET_S = 6.0
"""Longer than a slowed successor takes to start its node, so one that was going to has done so."""

SLOW_START = """
import sys, time
if "supervise" in sys.orig_argv:
    time.sleep(3)
"""
SLOW_END = """
import sys, time
if "supervise" in sys.orig_argv:
    from poolhouse import node_supervise
    ended = node_supervise.end

    def end(child, state):
        ended(child, state)
        with open(state.parent / "ended", "a") as out:
            out.write(f"<{child.pid}>")
        time.sleep(3)

    node_supervise.end = end
"""
CANNOT_EXEC = """
import os, sys
if "--succeed" in sys.orig_argv:
    os.remove(sys.executable)   # it runs, and says it waits, but nothing can be replaced by it any more
"""
ENDS_WAITING = """
import sys, time
if "--succeed" in sys.orig_argv:
    from poolhouse import node_handover
    waits = node_handover.wait_turn

    def wait_turn(state, lock, token, stopping):
        said = []

        def gone():   # one second after it has said that it waits: seen, and before the node it waits for has ended
            if not said and (state / node_handover.WAITING).exists():
                said.append(time.monotonic() + 1)
            return stopping() or bool(said) and time.monotonic() > said[0]

        return waits(state, lock, token, gone)

    node_handover.wait_turn = wait_turn
"""
UPDATER = """
import subprocess, sys
if "supervise" in sys.orig_argv:
    from poolhouse import build_update

    def wanted(checkout):
        return (checkout.parent / "wanted").read_text()

    def ensure(checkout):
        done = subprocess.run([sys.executable, str(checkout.parent / "ensure.py"), str(checkout.parent)], capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout[-1000:] + done.stderr[-1000:]

    look = build_update.update_once

    def update_once(state=None, **kwargs):
        result = look(state, **kwargs)
        with open(state.parent / "looks", "a") as out:
            out.write(f"<{result.action}> {result.detail[:600]!r}\\n")
        return result

    build_update.update_once = update_once
    build_update.watch.__kwdefaults__["every"] = 1.0
    build_update.watch.__kwdefaults__["steps"] = build_update.Steps(
        fetch=lambda checkout: (0, ""), head=wanted, published=wanted, ensure=ensure)
"""
STAND_IN_ENSURE = '''"""Stand-in for `runtime ensure` (it builds nothing): selects the runtime named in next.json, moves the node with the
real `swap`, then goes on working and reports at length to the supervisor that started it."""
import json, sys, time
from pathlib import Path

from poolhouse import node_launch, runtime, worktreerules
from poolhouse.lock import only_one

root = Path(sys.argv[1])
row = json.loads((root / "next.json").read_text())
with only_one(worktreerules.cutover_lock(root / "source"), timeout=15, note="stand-in for runtime ensure"):
    runtime.publish(runtime.Runtime(Path(row["prefix"]), row["commit"], "0.0.0", runtime.identity()))
moved = node_launch.swap(root / "node", boundary_wait_s=60)
time.sleep(5)
print(json.dumps(moved), "x" * 200_000, flush=True)
(root / "ensured").write_text(moved["action"])
'''


@pytest.fixture(scope="session")
def built() -> Path:
    """The node binary the runner built before the run."""
    return runner_binary()


class Device:
    """One state root: its source checkout, its runtimes, and every process that names a path below it."""

    def __init__(self, root: Path, built: Path) -> None:
        self.root, self.built = root, built
        self.state, self.source = root / "node", root / "source"
        self.commits: dict[Path, str] = {}
        subprocess.run(["git", "init", "-q", "-b", "dev", str(self.source)], check=True)
        self._commit()
        runtime_store.write_state({"checkout": str(self.source)})

    def _commit(self) -> str:
        head = commit(self.source, f"source-{len(self.commits)}")
        git(self.source, "update-ref", "refs/remotes/origin/dev", head)
        return head

    def install(self, *, newer: bool = True, tail: bytes | None = b"", hook: str = "", files: dict[str, str] | None = None,
                select: bool = True) -> Path:
        """A verified runtime tree of its own commit, its node the runner's binary with ``tail`` appended (another checksum), or no
        program at all for a ``tail`` of None. ``newer`` dates its verification after every process now running."""
        head = self._commit() if self.commits else git(self.source, "rev-parse", "HEAD")
        family = runtime.directory() / head
        prefix = family / uuid.uuid4().hex
        family.mkdir(parents=True)
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(prefix)], check=True)
        site = site_of(prefix)
        shutil.copytree(ROOT / "src" / "poolhouse", site / "poolhouse", ignore=shutil.ignore_patterns("__pycache__"))
        (site / "poolhouse" / "fleet" / "built-from").write_text(head)
        (site / "poolhouse-0.0.0.dist-info").mkdir()
        (site / "poolhouse-0.0.0.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: poolhouse\nVersion: 0.0.0\n")
        theirs = sorted({sysconfig.get_paths()[key] for key in ("purelib", "platlib")})   # the dependencies, with their own .pth files
        (site / "00-dependencies.pth").write_text("".join(f"import site; site.addsitedir({one!r})\n" for one in theirs))
        for name, text in (files or {}).items():
            (site / name).write_text(text)
        if hook:
            (site / "handover_hook.py").write_text(hook)
            (site / "zz-hook.pth").write_text("import handover_hook\n")
        binary = prefix / "made-node"
        binary.write_bytes(b"not a program\n" if tail is None else self.built.read_bytes() + tail)
        node_binary.install(prefix, binary, commit=head)
        (prefix / "verified.json").write_text(json.dumps({"verified_at": time.time() + (60 if newer else 0), "commit": head,
                                                          "identity": runtime.identity(), "version": "0.0.0"}))
        for path in (runtime.directory(), family, prefix):
            runtime.protect(path)
        self.commits[prefix] = head
        if select:
            self.select(prefix)
        return prefix

    def select(self, prefix: Path) -> None:
        with only_one(worktreerules.cutover_lock(self.source), timeout=30, note="test runtime selection"):
            runtime.publish(runtime.Runtime(prefix, self.commits[prefix], "0.0.0", runtime.identity()))

    def start(self, prefix: Path) -> psutil.Process:
        """`ensure` run by ``prefix``'s own interpreter, as a client of that runtime does; its supervisor, once the node answers."""
        python = runtime.Runtime(prefix, "", "", "").python
        done = subprocess.run([str(python), "-I", "-m", "poolhouse.node_launch", "ensure", "--state", str(self.state), *ARGS],
                              capture_output=True, text=True, timeout=120, env=runtime.environment())
        assert done.returncode == 0, done.stdout + done.stderr + self.logs()
        return self.until(lambda: self.on(prefix), "a supervisor and a node of the first runtime")

    def supervisor(self) -> psutil.Process | None:
        return node_supervise.owned(self.state, node_supervise.running(self.state), "supervisor")

    def node_on(self, prefix: Path) -> int:
        """The pid of the answering node when it is the one recorded and runs ``prefix``'s binary, else 0."""
        said, run = node_health(self.state), node_supervise.running(self.state)
        ran = bool(said) and said["pid"] == run.get("pid") and run.get("sha256") == node_binary.record_of(prefix)["sha256"]
        return said["pid"] if ran else 0

    def on(self, prefix: Path) -> psutil.Process | None:
        """The supervisor, when it runs from ``prefix`` and so does the node it keeps."""
        found = self.supervisor()
        try:
            return found if found and runs_from(found, prefix) and self.node_on(prefix) else None
        except psutil.Error:
            return None

    def processes(self, prefix: Path | None = None) -> list[psutil.Process]:
        """Every process whose command line names a path under this state root, or under ``prefix``."""
        found, under = [], str(prefix or self.root)
        for process in psutil.process_iter(["cmdline"]):
            if process.pid != os.getpid() and any(under in word for word in process.info["cmdline"] or []):
                found.append(process)
        return found

    def logs(self) -> str:
        said = []
        for name in ("node.log", "supervisor.log", "looks"):
            path = self.state / name if name != "looks" else self.root / name
            if path.is_file():
                said.append(f"--- {name}\n{path.read_text(encoding='utf-8', errors='replace')[-3000:]}")
        said += [f"--- running: {process.pid} {process.info['cmdline']}" for process in self.processes()]
        return "\n".join(said)

    def noted(self) -> str:
        path = self.state / "node.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def until(self, check, what: str, within_s: float = 90.0):
        deadline = time.monotonic() + within_s
        while time.monotonic() < deadline:
            if found := check():
                return found
            time.sleep(0.05)
        pytest.fail(f"no {what} within {within_s:.0f}s\n{self.logs()}", pytrace=False)

    def goes_on(self, supervisor: psutil.Process, said: str) -> None:
        """``supervisor`` reports ``said`` about a handover it tried, and is still there."""
        self.until(lambda: not supervisor.is_running() or said in self.noted(), f"report that {said}")
        assert supervisor.is_running(), f"the supervisor left for a successor that could not take its place\n{self.logs()}"

    def stays_down(self) -> None:
        """Every process of this root leaves, and none comes back."""
        self.until(lambda: not self.processes(), "end of every process under this root", 30)
        time.sleep(QUIET_S)
        assert [p.info["cmdline"] for p in self.processes()] == [], self.logs()
        assert node_health(self.state) is None

    def stop(self) -> None:
        assert node_launch.stop_node(self.state), self.logs()
        self.stays_down()

    def end(self) -> None:
        node_launch.stop_node(self.state, wait_s=5)
        deadline = time.monotonic() + 10
        while (left := self.processes()) and time.monotonic() < deadline:
            for process in left:   # every one of them runs from, or for, this test's own root
                with contextlib.suppress(psutil.Error):
                    process.kill()
            time.sleep(0.2)
        shutil.rmtree(self.root, ignore_errors=True)


def site_of(prefix: Path) -> Path:
    return prefix / ("Lib/site-packages" if is_windows() else f"lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages")


def runs_from(process: psutil.Process, prefix: Path) -> bool:
    try:
        return os.path.normcase(process.cmdline()[0]).startswith(os.path.normcase(str(prefix) + os.sep))
    except (psutil.Error, OSError):   # it has exited, so it runs from nowhere
        return False


@pytest.fixture
def device(monkeypatch, built):
    root = Path(tempfile.mkdtemp(prefix="mlh $(x)&")).resolve()   # punctuation a shell would act on, in every path
    monkeypatch.setenv("POOLHOUSE_HOME", str(root))
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    monkeypatch.setenv("POOLHOUSE_NODE_LAN", "off")
    monkeypatch.setenv(build_update.OFF_ENV, "off")
    made = Device(root, built)
    yield made
    made.end()


def test_an_older_supervisor_hands_its_node_to_one_from_the_selected_runtime(device):
    old = device.install(newer=False)
    first = device.start(old)
    before = [first.pid] if not is_windows() else [first.pid, first.parent().pid]   # there the venv's launcher and its interpreter
    new = device.install(tail=b"2")
    second = device.until(lambda: device.on(new), "a supervisor and a node of the new runtime", 120)
    assert second.cmdline()[second.cmdline().index("supervise"):][:len(ARGS) + 3] == ["supervise", "--state", str(device.state), *ARGS]
    if is_windows():
        device.until(lambda: not any(psutil.pid_exists(pid) for pid in before), "end of the older supervisor", 30)
    else:
        assert second.pid == first.pid, "replaced in place, so the recorded pid still takes a stop"
    assert device.until(lambda: not device.processes(old), "end of everything of the old runtime", 30)
    device.stop()


def test_a_stop_while_the_successor_starts_leaves_nothing_running(device):
    old = device.install(newer=False)
    device.start(old)
    new = device.install(tail=b"2", hook=SLOW_START)
    device.until(lambda: [p for p in device.processes(new) if "supervise" in p.info["cmdline"]], "successor", 90)
    device.stop()


@pytest.mark.skipif(is_windows(), reason="Windows has no exec in place")
def test_a_stop_just_after_the_exec_leaves_nothing_running(device):
    old = device.install(newer=False)
    first = device.start(old)
    new = device.install(tail=b"2", hook=SLOW_START)
    device.until(lambda: runs_from(first, new), "exec of the new runtime in the supervisor's place", 90)
    device.stop()


def test_a_stop_while_the_node_is_ended_for_the_handover_leaves_nothing_running(device):
    old = device.install(newer=False, hook=SLOW_END)
    device.start(old)
    new = device.install(tail=b"2")
    moved = device.until(lambda: device.node_on(new), "a node of the new runtime under the old supervisor")
    ended = device.root / "ended"
    device.until(lambda: ended.is_file() and f"<{moved}>" in ended.read_text(), "end of that node for a successor", 60)
    device.stop()


def test_a_rolled_back_move_keeps_the_supervisor_and_a_good_one_replaces_it(device):
    old = device.install(newer=False)
    first = device.start(old)
    device.install(tail=None)
    node = device.until(lambda: node_supervise.pointer(device.state) and device.node_on(old), "the previous node back")
    time.sleep(QUIET_S)
    assert (first.is_running(), device.supervisor().pid, device.node_on(old)) == (True, first.pid, node), device.logs()
    good = device.install(tail=b"3")
    node_supervise.point(device.state, None)   # what a swap that succeeds does with a rollback's pin
    device.until(lambda: device.on(good), "a supervisor and a node of the good runtime", 120)
    device.stop()


def test_a_successor_that_cannot_start_leaves_the_supervisor_running(device):
    old = device.install(newer=False)
    first = device.start(old)
    bad = device.install(tail=b"2", files={"poolhouse/node_launch.py": "raise ImportError('a successor that cannot start')\n"})
    device.goes_on(first, "did not start")
    node = device.until(lambda: device.node_on(bad), "a node of the new runtime")
    time.sleep(QUIET_S)
    assert (device.supervisor().pid, device.node_on(bad)) == (first.pid, node), device.logs()
    assert runs_from(first, old)
    good = device.install(tail=b"3")   # one selected since is tried at once
    device.until(lambda: device.on(good), "a supervisor and a node of the good runtime", 120)
    device.stop()


def test_a_selected_runtime_that_fails_verification_never_gets_a_successor_on_the_old_interpreter(device):
    old = device.install(newer=False, hook=SLOW_END)   # the node's move takes long enough to break the runtime before the next look
    first = device.start(old)
    new = device.install(tail=b"2")
    (site_of(new) / "poolhouse" / "fleet" / "built-from").write_text("0" * 40)
    device.goes_on(first, "fails verification")
    node = device.until(lambda: device.node_on(new), "a node of the new runtime")
    time.sleep(QUIET_S)
    assert (device.supervisor().pid, device.node_on(new), runs_from(first, old)) == (first.pid, node, True), device.logs()
    device.stop()


@pytest.mark.skipif(is_windows(), reason="Windows has no exec in place")
def test_a_successor_that_cannot_be_executed_leaves_the_supervisor_running(device):
    old = device.install(newer=False)
    first = device.start(old)
    new = device.install(tail=b"2", hook=CANNOT_EXEC)
    device.goes_on(first, "cannot hand over")
    device.until(lambda: device.node_on(new), "the node started again")
    assert (device.supervisor().pid, runs_from(first, old)) == (first.pid, True), device.logs()
    device.stop()


@pytest.mark.skipif(not is_windows(), reason="only there is the successor another process")
def test_a_successor_that_ends_while_it_waits_leaves_the_supervisor_running(device):
    old = device.install(newer=False, hook=SLOW_END)
    first = device.start(old)
    new = device.install(tail=b"2", hook=ENDS_WAITING)
    device.goes_on(first, "ended while it waited")
    device.until(lambda: device.node_on(new), "the node started again")
    assert (device.supervisor().pid, runs_from(first, old)) == (first.pid, True), device.logs()
    device.stop()


def test_an_automatic_update_finishes_before_the_supervisor_hands_over(device, monkeypatch):
    monkeypatch.delenv(build_update.OFF_ENV)
    old = device.install(newer=False, hook=UPDATER)
    (device.root / "wanted").write_text(device.commits[old])
    device.start(old)
    new = device.install(tail=b"2", select=False)
    (device.root / "ensure.py").write_text(STAND_IN_ENSURE)
    (device.root / "next.json").write_text(json.dumps({"prefix": str(new), "commit": device.commits[new]}))
    (device.root / "wanted").write_text(device.commits[new])
    ensured, looks = device.root / "ensured", device.root / "looks"
    device.until(ensured.is_file, "end of the update's own process", 120)
    assert ensured.read_text() in ("swapped", "current"), device.logs()   # the supervisor may have moved the node before `swap` looked
    device.until(lambda: "<updated>" in looks.read_text(), "record of the update", 30)
    device.until(lambda: device.on(new), "a supervisor and a node of the new runtime", 120)
    device.stop()
