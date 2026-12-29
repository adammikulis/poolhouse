"""The daily checks of Poolhouse's core flows, which the device runs itself as jobs with a schedule (HANDOFF.md, section 0).

The definitions are data in the repository: ``daily/*.toml`` are job files of kind `sequence` whose steps are `check NAME`, and `CHECKS`
says what each name is, which job holds it and whether it needs the device to itself. The daemon installs each file as a job that repeats every day
(`poolhouse.schedule.keeper.install`), so a device keeps checking after a restart or an update with no session open and nobody asked. A check answers one of
`ok`, `failed` or `skipped` with the reason (a step's own states); a check that cannot be made says why and fails nothing.
`report` is what each check last came to, which the app lists.
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from poolhouse import (
    daily_checks,
    errors,
    harnessing,
    home,
    node_health,
    procscan,
    runtime_git,
    runtime_store,
)
from poolhouse.board import place
from poolhouse.board.client import Client
from poolhouse.fleet import autostart, autostart_prepare, launch
from poolhouse.hub import discover
from poolhouse.platform import start_process
from poolhouse.schedule import device, execute, local_compute, stale_processes
from poolhouse.serve import broker_holds, broker_wire, reclaim
from poolhouse.serve.broker import BrokerError
from poolhouse.serve.manager import measurement_on_the_card, measurement_said
from poolhouse.serve.ports import DEFAULT_HOST

__all__ = [
    "CHECKS",
    "DAILY",
    "SCRATCH_BOARD",
    "SENTINEL",
    "Check",
    "Turn",
    "agent_round_trip",
    "app_answers",
    "free_card",
    "host_runtime",
    "kill_helper",
    "names",
    "report",
    "step",
]

DAILY = Path(__file__).with_name("daily")
"""The job files the repository ships: one per job, each line `check NAME`."""
EVERY_S = 24 * 3600.0
WINDOW_S = 23 * 3600.0
"""A daily job may start until this long after its time, so a computer busy or asleep at the time still checks the same day."""
BY = {"who": daily_checks.WHO, "sessions": []}
AGENT_ENV = {"POOLHOUSE_AGENT": "1"}
"""What the card check runs `poolhouse serve down` with: the job is not a person, so its `down` leaves a live holder that is not its
own (`poolhouse.serve.freeing`) and says who holds the card, as an agent's does (docs/serving.md)."""
SENTINEL = "poolhouse-daily-check-sentinel"
"""What the processes a test run must leave alone carry in their words, so the check (and a test) finds them."""
HOST_WAIT_S = 90.0
"""How long a host that has not yet followed an update is given to: it follows when nothing is running."""
LOG_BYTES = 4 * 1024 * 1024
TRACEBACK = re.compile(r"^Traceback \(most recent call last\):\n(?:[ \t].*\n)*(\S.*)$", re.MULTILINE)
CHILD = (
    "import subprocess, sys, time\n"
    "from poolhouse.serve.process import kill_process_tree\n"
    "grand = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
    "time.sleep(0.2)\n"
    "kill_process_tree(grand.pid, grace_s=5.0)\n"
    "grand.wait()\n")
"""What the kill-helper check runs: a process that starts a child and ends its tree with the helper Poolhouse ends processes with
(`poolhouse.serve.process.kill_process_tree`). It is not a test run."""
TEST_S = 120.0
TASK = "Reply with the one word: ready."
TASK_HOURS = 0.5
SCRATCH_BOARD = "daily-check"
"""The board the round trip's scratch project is registered as, the same every day, only while the check runs."""

Result = tuple[str, str]
"""A check's answer: ``ok``, ``failed`` or ``skipped``, and why."""


@dataclass(frozen=True)
class Check:
    name: str
    flow: str
    """The core flow it proves, in the words the app shows."""
    job: str
    """The file of `DAILY` (without its suffix) whose job holds it."""
    alone: bool
    """Whether it needs the card empty: its step then reserves the device, stopping nothing, and is skipped with why when it cannot
    (`poolhouse.schedule.runner`)."""
    run: Callable[[Any, dict[str, Any]], Result]


def _command(run: Any, words: Sequence[str], cwd: Path, within: float = 0.0, env: Mapping[str, str] | None = None) -> int:
    """The exit status of ``words``, run as the job's own step so a cancel or the job's time ends it; one that is ended says why."""
    if run is None:
        raise ValueError("a command is run as a step of a job: this check has no job's run")
    code, why = run.command(list(words), cwd=cwd, env={**os.environ, **(env or {})}, within=within)
    return code or (1 if why else 0)


# -- free the graphics card ---------------------------------------------------------------------------------------------------

def free_card(*, down: Callable[[], int] | None = None, wire: Any = None, run: Any = None, reservation_pid: int | None = None) -> Result:
    """`poolhouse serve down`, then the broker is asked what holds the device: nothing may, but this job's own reservation, which the
    process of the job (this one, or ``reservation_pid``) holds."""
    wire = wire or broker_wire
    code = (down or (lambda: _command(run, [sys.executable, "-P", "-B", "-m", "poolhouse.serve.cli", "down"], home.home(), 300.0,
                                                   AGENT_ENV)))()
    try:
        status = wire.status()
    except (BrokerError, OSError, RuntimeError, ValueError) as why:
        if str(why).startswith("no broker is running"):
            return ("failed", f"poolhouse serve down exit {code}") if code else ("ok", "no broker runs, so nothing holds the card")
        return "failed", f"the model broker could not be asked: {why}"
    held = [f"port {one.get('port')} serves {one.get('model')}"
            + "".join(f", held by pid {who.get('pid')} ({who.get('label') or 'no label'})" for who in one.get("holders") or [])
            for one in status.get("servers") or []]
    for name, claim in (status.get("claims") or {}).items():
        if name == broker_holds.JOB_CLAIM and claim.get("pid") == (reservation_pid or os.getpid()):
            continue
        purpose = (claim.get("info") or {}).get("purpose") or name
        held.append(f"{purpose} (pid {claim.get('pid') or '?'})")
    waiting = [f"{one.get('purpose') or 'a request'} (pid {one.get('pid') or '?'}, {one.get('requester') or 'unknown'})"
               for one in status.get("queue") or []]
    if held:
        return "failed", (f"poolhouse serve down exit {code}; " if code else "poolhouse serve down ") + f"left the card held: {'; '.join(held)}"
    if code and not (code == 1 and waiting):   # 1 is `down` leaving a live waiter that is not its own, which is named below
        return "failed", f"poolhouse serve down exit {code}, and nothing is listed as holding the card"
    said = "poolhouse serve down left nothing holding the card"
    if waiting:   # asked behind this job's reservation: it holds nothing, and an agent's `down` does not signal it
        said += f"; it left a request waiting behind this reservation, not signalled: {'; '.join(waiting)}"
    return "ok", said


# -- the installed host follows the selected runtime --------------------------------------------------------------------------

def host_runtime(*, selected: str | None = None, health: Callable[[], Mapping[str, Any] | None] | None = None,
                 wait_s: float = HOST_WAIT_S, look_s: float = 3.0, stop: Callable[[], str] = lambda: "") -> Result:
    """The commit the host on the app's port answers with is the selected runtime's, given ``wait_s`` to follow an update."""
    chosen = (runtime_store.selection().get("commit") if selected is None else selected) or ""
    if not chosen:
        return "skipped", "no installed runtime is selected: this host runs from a source checkout"
    ask = health or (lambda: launch.host_on(launch.HTTP_PORT)[0])
    deadline = time.monotonic() + wait_s
    while True:
        said = ask()
        if said is None:
            return "skipped", f"no host answers on port {launch.HTTP_PORT}, so there is nothing to compare"
        ran = str(said.get("commit") or "")
        if ran == chosen:
            return "ok", f"the host runs the selected runtime, {chosen[:7]}"
        if why := stop():
            return "skipped", f"the check was ended before the host answered the selected runtime: {why}"
        if time.monotonic() >= deadline:
            return "failed", f"the host runs {ran[:7] or 'an unknown commit'} and the selected runtime is {chosen[:7]}: it did not follow"
        time.sleep(look_s)


# -- the app answers on its port and its log has no traceback since it started ------------------------------------------------

def _daemon_logs() -> tuple[Path, ...]:
    """The files a host of this device can be writing: one for each of the two installers of its login unit."""
    return autostart_prepare.role_log("pool-daemon"), autostart.daemon_log(home.home())


def _since_start(where: Path, host: str) -> str | None:
    """What ``where`` holds after the line the host ``host`` (its `launcher_control`) printed once it had started, or None when
    the last `LOG_BYTES` of it hold no such line."""
    with where.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - LOG_BYTES))
        text = handle.read().decode("utf-8", "replace")
    starts = list(re.finditer(rf'^  device \{{.*"launcher_control": "{re.escape(host)}".*$', text, re.MULTILINE))
    return text[starts[-1].end():] if starts else None


def app_answers(*, health: Callable[[], Mapping[str, Any] | None] | None = None, log: Path | None = None) -> Result:
    """The app answers on its port, and the log of the host that answers holds no traceback after that host's start line. The line
    names the host, so what an earlier or another one left in a log is not held against it."""
    said = (health or (lambda: launch.host_on(launch.HTTP_PORT)[0]))()
    if said is None:
        return "failed", f"nothing answers on port {launch.HTTP_PORT}"
    logs = (log,) if log else _daemon_logs()
    read = []
    for where in logs:
        try:
            since = _since_start(where, str(said.get("launcher_control") or ""))
        except OSError:
            continue
        read.append(where)
        if since is None:
            continue
        if found := TRACEBACK.search(since):
            return "failed", f"it answers, and its log holds a traceback after the start: {found[1][:200]}"
        return "ok", "it answers and its log holds no traceback since it started"
    if not read:
        return "skipped", (f"it answers; there is no daemon log at {' or '.join(map(str, logs))} to read "
                           "(the host was not started by autostart)")
    return "skipped", (f"it answers; the start line of the host that answers is not in the last {LOG_BYTES >> 20} MiB of "
                       f"{' or '.join(map(str, read))}")


# -- an ordinary test run signals no process outside itself -------------------------------------------------------------------

def _status(one: psutil.Process) -> str:
    try:
        return one.status()
    except psutil.Error:
        return ""


def _stopped() -> set[int]:
    return {one.pid for one, held in procscan.readable(["status"]) if held.get("status") == psutil.STATUS_STOPPED}


def kill_helper(*, tests: Callable[[], int] | None = None, run: Any = None,
                measuring: Callable[[], dict[str, Any] | None] = measurement_on_the_card) -> Result:
    """The helper that ends a run's processes, tried on a run of its own (`CHILD`) with three processes of this check's beside it, each
    in a session of its own and none the run's: every one must be alive and not stopped afterwards, and no process that ran before may
    be stopped. This is **not** a test run, so it does not prove an ordinary test run signals nothing outside itself; that stays a live
    proof (HANDOFF.md, section 0). A process stopped or ended by hand in these seconds is read as signalled. Nothing of a source
    checkout is run, so it is the same on an installed runtime. It is skipped while a benchmark measures, which its processes would disturb."""
    if held := measuring():
        return "skipped", f"a measurement runs, which this check's processes would disturb: {measurement_said(held)}"
    stopped_before = _stopped()
    kept: list[tuple[subprocess.Popen, float]] = []
    try:
        for word in ("pytest", "poolhouse test", "poolhouse"):
            child = start_process([sys.executable, "-P", "-B", "-c", "import time; time.sleep(3600)", SENTINEL, word],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            kept.append((child, psutil.Process(child.pid).create_time()))
        reach = {"PYTHONPATH": str(Path(__file__).resolve().parents[2])}
        code = (tests or (lambda: _command(run, [sys.executable, "-P", "-B", "-c", CHILD], home.home(), TEST_S, reach)))()
        gone = []
        for child, started in kept:
            try:
                alive = child.poll() is None and psutil.Process(child.pid).create_time() == started
            except psutil.Error:
                alive = False
            if not alive or _status(psutil.Process(child.pid)) == psutil.STATUS_STOPPED:
                gone.append(f"pid {child.pid} {'was stopped' if alive else 'ended'}")
        gone += [f"pid {pid} was stopped" for pid in sorted(_stopped() - stopped_before - {child.pid for child, _ in kept})]
        if gone:
            return "failed", (f"the helper that ends a run's processes (or something else) signalled a process outside the run: "
                              f"{'; '.join(gone)}; a stop or an end by hand in these seconds looks the same")
        if code:
            return "failed", f"the run the check makes of its own exited {code}"
        return "ok", f"the helper ended the run's own tree and left the check's {len(kept)} other processes, and every process that was running, alone"
    finally:
        for child, _started in kept:
            child.kill()
            child.wait()


# -- a local agent job round trip --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Turn:
    """How a check learns whether it is its turn on the card, and how long it waits for it."""

    claimed: Callable[[], list[str]] = device.claimed
    """The measurements, claims and loads that make a lease wait, each named."""
    served: Callable[[], list[str]] = device.served
    """Every server up, named with who holds it."""
    full: Callable[[str], bool] = reclaim.all_busy
    """Whether every slot of the server at an address is working."""
    wait_s: float = device.STEP_WAIT_S
    look_s: float = 15.0


def _waited(run: Any, turn: Turn, serving: Callable[[], tuple[int, str] | None]) -> tuple[tuple[int, str] | None, str]:
    """Wait for a turn, at most ``turn.wait_s``: behind a measurement, a claim or a load, and while every slot of the served model is
    working. ``(the server to take, why the check had no turn)``: the why is "" once it has its turn."""
    began, said = time.monotonic(), ""
    while True:
        up = serving()
        why = "; ".join(turn.claimed())
        if not why and up and turn.full(f"http://{DEFAULT_HOST}:{up[0]}"):
            why = f"every slot of the model on port {up[0]} is working for others"
        if not why:
            return up, ""
        if stopped := run.stop():
            return up, f"the check was ended while it waited its turn: {stopped}"
        if time.monotonic() - began >= turn.wait_s:
            return up, f"the check had no turn in {turn.wait_s / 60:g} minutes: {why}"
        if why != said:
            run.say(f"waiting its turn: {why}")
            said = why
        time.sleep(turn.look_s)


@contextlib.contextmanager
def _scratch_project() -> Iterator[Path]:
    """A new empty git project under the temporary folder, registered with the node while the block runs: a coding session works in a
    registered project and never in or around Poolhouse's state (`poolhouse.isolation.places`), where the job's own folder is. What an
    interrupted check left registered is removed first: the node adds no second folder to it."""
    client = Client(node_health.default_state())
    with contextlib.suppress(errors.Denied):   # nothing is registered
        place.remove(client, SCRATCH_BOARD)
    folder = Path(tempfile.mkdtemp(prefix="poolhouse-daily-check-")).resolve()
    try:
        runtime_git.git(folder, "init", "-q", env=runtime_git.environment(account=True))
        place.take(client, folder, folder, board=SCRATCH_BOARD)
        try:
            yield folder
        finally:
            place.remove(client, SCRATCH_BOARD)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def agent_round_trip(run: Any, step: dict[str, Any], *, models: Callable[[], list[Any]] | None = None, turn: Turn | None = None) -> Result:
    """A local agent job answers a one-line task through the broker's lease, in a project made for it (`_scratch_project`). With a server
    up it takes that one as it stands, and starts, stops and reloads none; with none up it takes the smallest installed model, which
    the lease loads. Either way it waits its turn first (`_waited`)."""
    turn = turn or Turn()
    widest = functools.partial(harnessing.widest_up, harnessing.PROMPT_WINDOW)

    def installed() -> list[Any]:
        return [one for one in (models or discover.discover)() if str(one.format) == "gguf"]

    if not widest() and not installed():
        return "skipped", "no model is installed, so no local agent job can be asked"
    up, why = _waited(run, turn, widest)
    if why:
        return "skipped", why
    if not up and (others := turn.served()):
        return "skipped", (f"no server up can carry an agent job ({harnessing.PROMPT_WINDOW:,} tokens a slot of a shared model), and "
                           f"the check starts no second one: {'; '.join(others)}")
    if not up and not (held := installed()):
        return "skipped", "no model is installed, so no local agent job can be asked"
    model = up[1] if up else str(min(held, key=lambda one: one.size_bytes).path)
    with _scratch_project() as project:
        asked = {"models": [model], "task": TASK, "project": str(project), "edit": False, "kind": "check",
                 "name": "daily-check", "no_review": True, "hours": TASK_HOURS, "served": bool(up)}
        return execute._one_agent_job(run, asked, model, f"daily-check-{run.job.id[-4:]}-{step['n']}")


# -- the definitions and what the device does with them ----------------------------------------------------------------------

RUNNERS: dict[str, Callable[[Any, dict[str, Any]], Result]] = {
    "free-card": lambda run, _step: free_card(run=run),
    "agent-round-trip": agent_round_trip,
    "host-runtime": lambda run, _step: host_runtime(stop=run.stop),
    "app-answers": lambda _run, _step: app_answers(),
    "kill-helper": lambda run, _step: kill_helper(run=run),
    "local-compute-used": lambda _run, _step: local_compute.used(),
    "no-stale-processes": lambda _run, _step: stale_processes.check(),
}
CHECKS: tuple[Check, ...] = tuple(Check(name, flow, job, alone, RUNNERS[name]) for name, flow, job, alone in daily_checks.DEFINITIONS)
report = daily_checks.report


def names() -> tuple[str, ...]:
    return tuple(one.name for one in CHECKS)


def step(run_: Any, step_: dict[str, Any]) -> Result:
    """The step's check, answered and said in the job's log: a check that cannot be made fails with why, never with a traceback."""
    one = next((each for each in CHECKS if each.name == step_["check"]), None)
    if one is None:   # a stored job that names a check this Poolhouse no longer ships
        return "failed", f"no check is named {step_['check']!r}: this Poolhouse does not ship it"
    run_.say(f"check {one.name}")
    try:
        state, why = one.run(run_, step_)
    except (OSError, ValueError, RuntimeError, ImportError, errors.Error) as error:   # a node's refusal included
        state, why = "failed", f"the check could not be made: {type(error).__name__}: {error}"
    run_.say(f"{one.name}: {state}" + (f": {why}" if why else ""))
    return state, why
