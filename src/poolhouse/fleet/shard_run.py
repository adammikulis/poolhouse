"""Running one accepted shard: a scratch checkout, the test runner on the named tier, a result."""

from __future__ import annotations

import contextlib
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from poolhouse import files, runtime_git, testentry
from poolhouse.credentials import child_environment
from poolhouse.owned_process import start

from . import member_watch, shard_box, shard_limits, shard_result, shard_runner, shard_tree

CUT_S = 2.0
"""How long to wait for the output of a run that has ended, whether it ended itself, ran out of time or was cancelled: what an ended process
wrote is in the pipe already, so only a process of the run that left its group (POSIX) can still hold the pipe open."""
STEP_S = 0.1
"""How long a read of the output waits before it looks at whether it was told to stop."""
ESCAPED = ("[a process of the run left its process group and still holds the run's output: this device did not end it and cannot say when "
           "it stops]")
MOST_LOG = 64 << 20
"""The output a runner may write before it is cancelled: a runaway test must not fill the disk."""
RESULT = "result.json"
QUIET = ("-c", "core.autocrlf=false", "-c", "core.safecrlf=false")
COMMIT = ("-c", "user.name=shard", "-c", "user.email=shard@localhost", *QUIET, "commit", "-q", "-m", "shard")
DROPPED = ("DEV_TEST_ID", "DEV_TEST_AGENT", "DEV_TEST_PYTEST_ENDPOINT", "DEV_TEST_PYTEST_TOKEN",
           "DEV_TEST_REMOTE_BROKER", "CLAUDECODE", "AI_AGENT", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ATTENDED",
           "CODEX_THREAD_ID", "CODEX_SESSION_ID", "POOLHOUSE_AGENT", "POOLHOUSE_BOARD", "POOLHOUSE_HOME",
           "POOLHOUSE_NONINTERACTIVE", "POOLHOUSE_SESSION_HARNESS", "POOLHOUSE_SESSION_ID", "POOLHOUSE_WORKSPACE_AGENT",
           "POOLHOUSE_WORKSPACE_DENYLIST", "POOLHOUSE_WORKSPACE_TOKEN", "PYTEST_ADDOPTS", "PYTEST_PLUGINS",
           "PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER")
"""What a run never inherits: the sender's say, an agent's markers (the runner behaves differently for an agent)."""


def shard_command(tree: Path, tier: str, files: list[str], junit: Path) -> list[str]:
    """The only command a shard runs: this device's test runner, in the environment Poolhouse keeps for it, for the tier."""
    return testentry.command(tier, "--no-reuse", f"--junitxml={junit}", *files, python=str(shard_runner.interpreter()))


def environment(base: Path) -> dict[str, str]:
    """The child environment: this device's, less secrets and the sender's say, with a private state root."""
    env = child_environment()
    for name in DROPPED:
        env.pop(name, None)
    private_home = base / "home"
    private_home.mkdir(parents=True, exist_ok=True)
    (base / "slots").mkdir(exist_ok=True)
    for name in ("SSH_AUTH_SOCK", "GPG_AGENT_INFO", "HOMEDRIVE", "HOMEPATH"):
        env.pop(name, None)
    env.update({"POOLHOUSE_HOME": str(base / "state"), "HOME": str(private_home),
                "USERPROFILE": str(private_home), "APPDATA": str(private_home), "LOCALAPPDATA": str(private_home),
                "XDG_CONFIG_HOME": str(private_home), "XDG_CACHE_HOME": str(private_home),
                "TMP": str(base), "TEMP": str(base), "TMPDIR": str(base), "DEV_TEST_SLOTS_DIR": str(base / "slots"),
                "PYTHONDONTWRITEBYTECODE": "1"})
    return env


def checkout(data: bytes, digest: str, tree: Path) -> None:
    """Unpack the verified tree and give it a git history of one commit, as the runner expects."""
    shard_tree.unpack(data, digest, tree)
    env = environment(tree.parent)
    for step in ((*QUIET, "init", "-q"), (*QUIET, "add", "--all"), COMMIT):
        runtime_git.git(tree, *step, env=env, timeout=600)


def cpu_seconds() -> float:
    """CPU seconds spent so far by this process's finished children."""
    times = os.times()
    return times.children_user + times.children_system


def read_some(pipe, stop: threading.Event) -> bytes:
    """The bytes that are in ``pipe`` now (waiting for some), b"" at its end or once ``stop`` is set. On POSIX a process of the run that left its
    group holds the pipe open after the run is over, so the wait is in steps; a Windows Job ends every process of the run with it."""
    if sys.platform == "win32":
        return os.read(pipe.fileno(), 65536)
    while not stop.is_set():
        if select.select([pipe], [], [], STEP_S)[0]:
            return os.read(pipe.fileno(), 65536)
    return b""


def keep_output(pipe, out, flooded: threading.Event, stop: threading.Event) -> None:
    """Copy a runner's output into ``out`` as it arrives, up to MOST_LOG bytes, then only drain it, so the disk stays bounded; it ends with the
    output or when ``stop`` is set, and writes nothing after that."""
    kept = 0
    while chunk := read_some(pipe, stop):
        if stop.is_set():
            return
        if kept <= MOST_LOG:
            out.write(chunk[:MOST_LOG + 1 - kept])
            kept += len(chunk)
        if kept > MOST_LOG:
            flooded.set()


@dataclass
class Limit:
    """How long a run may take, the event that cancels it from outside, and what else it may spend (``caps``, read in ``scratch``)."""

    seconds: int
    cancel: threading.Event = field(default_factory=threading.Event)
    caps: shard_limits.Caps = field(default_factory=shard_limits.Caps)
    scratch: Path | None = None
    started: Callable[[int], object] | None = None
    group_file: Path | None = None
    also: tuple[Path, ...] = ()
    """Folders besides ``scratch`` that the run writes, counted against the same caps."""
    """Where the run's process group is said (POSIX): the node ends that group if it has to end this executor by force."""
    """Told the runner's process id once it runs, never before (`member_watch` samples what is below it)."""


def tell_group(path: Path, group: int) -> None:
    """Write the process group of the run where the node reads it, whole or not at all. It has said `starting` since before the run began (`run_shard`),
    so a node that finds that and no group knows the run's group is not known to it, and does not call the run gone."""
    with contextlib.suppress(OSError):
        files.write_text(path, str(group))


def execute(argv: list[str], tree: Path, env: dict[str, str], log: Path, limit: Limit) -> int:
    """Run ``argv`` under an owned handle; return 124 on the time limit, 125 over a cap of processes, memory or scratch disk, 130 on cancellation."""
    flooded, stop = threading.Event(), threading.Event()
    with log.open("wb") as out:
        proc = start(argv, cwd=tree, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL)
        if limit.group_file and sys.platform != "win32":
            tell_group(limit.group_file, proc.pid)
        if limit.started:
            limit.started(proc.pid)
        reader = threading.Thread(target=keep_output, args=(proc.stdout, out, flooded, stop), daemon=True)
        reader.start()
        deadline = time.monotonic() + limit.seconds
        watch = shard_limits.Watch(limit.caps, proc.pid, limit.scratch or tree, time.monotonic, limit.also)
        code = None
        try:
            while code is None:
                code = proc.poll()
                if code is not None:
                    break
                over = watch.breach()
                if limit.cancel.is_set():
                    proc.cancel()
                    code = 130
                elif over:
                    proc.cancel()
                    out.write(f"\n[the run was ended: {over}]\n".encode())
                    code = shard_limits.LIMITED
                elif time.monotonic() >= deadline or flooded.is_set():
                    proc.cancel()
                    code = 124
                else:
                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        finally:
            proc.close()
            watch.close()
            if limit.group_file:  # the run is reaped: its number is no one's to name any more
                limit.group_file.unlink(missing_ok=True)
        reader.join(CUT_S)
        if reader.is_alive():
            stop.set()
            reader.join(CUT_S)
            out.write(f"\n{ESCAPED}\n".encode())
        return 124 if flooded.is_set() else code


def run_shard(shard: dict, data: bytes, folder: Path,
              command: Callable[[Path, str, list[str], Path], list[str]] = shard_command,
              cancel: threading.Event | None = None) -> dict:
    """Run ``shard`` in a scratch checkout and write ``result.json`` in ``folder``.

    The checkout and home are in a temporary folder outside the node's state. The macOS fence limits what a test may access;
    other platforms execute the invited member's code as this device's user. Results are read as regular files. `member_watch` looks on
    and changes nothing: it is told the scratch folders (they are outside ``folder``), the runner's process once it exists, and, once the
    result is written, the output as text read before the output file is deleted.
    """
    scratch = Path(tempfile.mkdtemp(prefix=f"poolhouse-shard-{os.getpid()}-"))  # the executor's number names it: the node sweeps what a kill leaves
    watch = member_watch.shard(folder, shard, data, run=[scratch])
    log = folder / "output.log"
    began, cpu = time.monotonic(), cpu_seconds()
    box, junit, output = None, scratch / "junit.xml", ""
    group_file = folder / "run.group"
    if sys.platform != "win32":
        group_file.write_text("starting")  # the node reads this only when it must end this executor by force
    try:
        box = shard_box.open_box(scratch, reads=(str(shard_runner.folder()),))
        root = box.root if box else scratch
        watch.own(root)  # the fence's real path of the scratch folder, which may be spelled another way
        tree, junit = root / "tree", root / "junit.xml"
        checkout(data, shard["tree_sha256"], tree)
        limit = Limit(shard["timeout_s"], cancel or threading.Event(), shard_limits.caps_for(scratch), scratch, watch.start, group_file,
                      (box.temp,) if box else ())
        code = 0
        if not shard_runner.ready():   # the first time: an install is part of the run, so cancel and the time limit end it too
            installing = child_environment()
            installing["PYTHONPATH"] = str(shard_runner.PACKAGES)
            code = execute([sys.executable, "-P", "-c", shard_runner.COMMAND], scratch, installing, log, limit)
            limit.seconds = max(0, limit.seconds - int(time.monotonic() - began))
        if not code:
            argv = command(tree, shard["tier"], shard["files"], junit)
            env = testentry.environment(tree, box.environment(tree) if box else environment(scratch))
            if not testentry.carries(tree):
                env["PYTHONPATH"] = os.pathsep.join(each for each in (str(shard_runner.PACKAGES), env.get("PYTHONPATH", "")) if each)
            code = execute(box.wrapped(argv) if box else argv, tree, env, log, limit)
        tail = log.read_text(errors="replace")[-shard_result.MOST_TAIL:] if log.is_file() else ""
        result = shard_result.build(shard, junit, code, (time.monotonic() - began, cpu_seconds() - cpu), tail)
    except (OSError, ValueError, runtime_git.DeployError, subprocess.SubprocessError) as exc:
        result = {**shard_result.build(shard, junit, 70, (time.monotonic() - began, 0.0), str(exc)), "state": "failed"}
    finally:
        output = member_watch.tail(log)  # before the file goes: the decoy check reads what the run printed
        group_file.unlink(missing_ok=True)  # whatever failed before the run began, nothing names a run that is not there
        if box:
            box.close()
        shutil.rmtree(scratch, ignore_errors=True)
        log.unlink(missing_ok=True)
    (folder / RESULT).write_text(json.dumps(result))
    watch.ended(output)
    return result
