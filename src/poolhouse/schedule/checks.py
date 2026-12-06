"""The daily checks of Poolhouse's core flows, which the device runs itself as scheduled jobs (HANDOFF.md, section 0).

The definitions are data in the repository: ``daily/*.job`` are job files of `check NAME` lines, and `CHECKS` says what each name
is, which job holds it and whether it needs the device to itself. The daemon installs each file as a job that repeats every day
(`poolhouse.schedule.keeper.install`), so a device keeps checking after a restart or an update with no session open and nobody asked. A check answers one of
`ok`, `failed` or `skipped` with the reason (a step's own states); a check that cannot be made says why and fails nothing.
`report` is what each check last came to, which the app lists.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from poolhouse import daily_checks, home, paths, runtime_store
from poolhouse.fleet import launch
from poolhouse.hub import discover
from poolhouse.platform import start_process
from poolhouse.schedule import device, execute
from poolhouse.serve import broker_holds, broker_wire
from poolhouse.serve.broker import BrokerError

__all__ = ["CHECKS", "DAILY", "SENTINEL", "Check", "agent_round_trip", "app_answers", "free_card", "host_runtime", "names",
           "report", "step", "test_hygiene"]

DAILY = Path(__file__).with_name("daily")
"""The job files the repository ships: one per job, each line `check NAME`."""
EVERY_S = 24 * 3600.0
WINDOW_S = 23 * 3600.0
"""A daily job may start until this long after its time, so a computer busy or asleep at the time still checks the same day."""
BY = {"who": "Poolhouse (the daily checks)", "sessions": []}
SENTINEL = "poolhouse-daily-check-sentinel"
"""What the processes a test run must leave alone carry in their words, so the check (and a test) finds them."""
HOST_WAIT_S = 90.0
"""How long a host that has not yet followed an update is given to: it follows when nothing is running."""
LOG_BYTES = 4 * 1024 * 1024
START_LINE = re.compile(r"^  device \{", re.MULTILINE)
"""The line the daemon prints once it has started: what follows it in the log is since start."""
TRACEBACK = re.compile(r"^Traceback \(most recent call last\):\n(?:[ \t].*\n)*(\S.*)$", re.MULTILINE)
TEST = ("tests/test_budget_floors.py",)
"""The small file an ordinary test run is made on."""
TEST_S = 1800.0
TASK = "Reply with the one word: ready."
TASK_HOURS = 0.5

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
    """Whether it needs the device to itself: the job then waits for the broker to grant it (`poolhouse.schedule.device`)."""
    run: Callable[[Any, dict[str, Any]], Result]


def _command(run: Any, words: Sequence[str], cwd: Path, within: float = 0.0) -> int:
    """The exit status of ``words``, run as the job's own step so a cancel or the job's time ends it; one that is ended says why."""
    if run is None:
        raise ValueError("a command is run as a step of a job: this check has no job's run")
    code, why = run.command(list(words), cwd=cwd, env=dict(os.environ), within=within)
    return code or (1 if why else 0)


# -- free the graphics card ---------------------------------------------------------------------------------------------------

def free_card(*, down: Callable[[], int] | None = None, wire: Any = None, run: Any = None) -> Result:
    """`poolhouse-serve down`, then the broker is asked what holds the device: nothing may, but this job's own reservation."""
    wire = wire or broker_wire
    code = (down or (lambda: _command(run, [sys.executable, "-P", "-B", "-m", "poolhouse.serve.cli", "down"], home.home(), 300.0)))()
    try:
        status = wire.status()
    except (BrokerError, OSError, RuntimeError, ValueError) as why:
        if str(why).startswith("no broker is running"):
            return ("failed", f"poolhouse-serve down exit {code}") if code else ("ok", "no broker runs, so nothing holds the card")
        return "failed", f"the model broker could not be asked: {why}"
    held = [f"port {one.get('port')} serves {one.get('model')}" for one in status.get("servers") or []]
    for name, claim in (status.get("claims") or {}).items():
        if name == broker_holds.JOB_CLAIM and claim.get("pid") == os.getpid():
            continue
        purpose = (claim.get("info") or {}).get("purpose") or name
        held.append(f"{purpose} (pid {claim.get('pid') or '?'})")
    if code:
        return "failed", f"poolhouse-serve down exit {code}" + (f"; still held: {'; '.join(held)}" if held else "")
    if held:
        return "failed", f"poolhouse-serve down left the card held: {'; '.join(held)}"
    return "ok", "poolhouse-serve down left nothing holding the card"


# -- the installed host follows the selected runtime --------------------------------------------------------------------------

def host_runtime(*, selected: str | None = None, health: Callable[[], Mapping[str, Any] | None] | None = None,
                 wait_s: float = HOST_WAIT_S, look_s: float = 3.0) -> Result:
    """The commit the host on the app's port answers with is the selected runtime's, given ``wait_s`` to follow an update."""
    chosen = (runtime_store.selection().get("commit") if selected is None else selected) or ""
    if not chosen:
        return "skipped", "no installed runtime is selected: this host runs from a source checkout"
    ask = health or (lambda: launch.already_running(launch.HTTP_PORT))
    deadline = time.monotonic() + wait_s
    while True:
        said = ask()
        if said is None:
            return "skipped", f"no host answers on port {launch.HTTP_PORT}, so there is nothing to compare"
        ran = str(said.get("commit") or "")
        if ran == chosen:
            return "ok", f"the host runs the selected runtime, {chosen[:7]}"
        if time.monotonic() >= deadline:
            return "failed", f"the host runs {ran[:7] or 'an unknown commit'} and the selected runtime is {chosen[:7]}: it did not follow"
        time.sleep(look_s)


# -- the app answers on its port and its log has no traceback since it started ------------------------------------------------

def app_answers(*, health: Callable[[], Mapping[str, Any] | None] | None = None, log: Path | None = None) -> Result:
    """The app answers on its port, and the daemon's log holds no traceback after the line it printed when it started."""
    if (health or (lambda: launch.already_running(launch.HTTP_PORT)))() is None:
        return "failed", f"nothing answers on port {launch.HTTP_PORT}"
    where = log or home.home() / "traind.log"
    try:
        with where.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - LOG_BYTES))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return "skipped", f"it answers; there is no daemon log at {where} to read (the host was not started by autostart)"
    starts = list(START_LINE.finditer(text))
    if not starts:
        return "skipped", f"it answers; the start line is not in the last {LOG_BYTES >> 20} MiB of {where}"
    if found := TRACEBACK.search(text, starts[-1].end()):
        return "failed", f"it answers, and its log holds a traceback after the start: {found[1][:200]}"
    return "ok", "it answers and its log holds no traceback since it started"


# -- an ordinary test run signals no process outside itself -------------------------------------------------------------------

_SOURCE: Any = object()


def test_hygiene(*, root: Any = _SOURCE, tests: Callable[[Path], int] | None = None, run: Any = None) -> Result:
    """Run an ordinary test run of one small file from the source checkout, with processes of its own beside it that are not the
    run's; every one of them must still be alive, and not stopped, afterwards."""
    where = paths.source_checkout() if root is _SOURCE else root
    if where is None or not (Path(where) / "scripts" / "test").is_file():
        return "skipped", "there is no source checkout with scripts/test on this computer to run a test in"
    where = Path(where)
    kept: list[tuple[subprocess.Popen, float]] = []
    try:
        for word in ("pytest", "scripts/test", "poolhouse"):
            child = start_process([sys.executable, "-P", "-B", "-c", "import time; time.sleep(3600)", SENTINEL, word],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            kept.append((child, psutil.Process(child.pid).create_time()))
        code = (tests or (lambda there: _command(run, [sys.executable, "-P", "-B", str(there / "scripts" / "test"), "all", *TEST,
                                                       "--no-reuse"], there, TEST_S)))(where)
        gone = []
        for child, started in kept:
            try:
                alive = child.poll() is None and psutil.Process(child.pid).create_time() == started
                stopped = alive and psutil.Process(child.pid).status() == psutil.STATUS_STOPPED
            except psutil.Error:
                alive = stopped = False
            if not alive or stopped:
                gone.append(f"pid {child.pid} {'was stopped' if alive else 'ended'}")
        if gone:
            return "failed", f"a test run signalled a process outside itself: {'; '.join(gone)}"
        if code:
            return "failed", f"the ordinary test run exited {code}"
        return "ok", f"a test run of {TEST[0]} left {len(kept)} processes outside it running"
    finally:
        for child, _started in kept:
            child.kill()
            child.wait()


# -- a local agent task round trip --------------------------------------------------------------------------------------------

def agent_round_trip(run: Any, step: dict[str, Any], *, models: Callable[[], list[Any]] | None = None,
                     blockers: Callable[[], list[str]] | None = None) -> Result:
    """When a model is installed and nothing holds the card, a local agent task answers a one-line task on the smallest installed
    model, through the broker's lease like any other; otherwise the check is skipped, and says why."""
    installed = [one for one in (models or discover.discover)() if str(one.format) == "gguf"]
    if not installed:
        return "skipped", "no model is installed, so no local agent task can be asked"
    if busy := (blockers or device.blockers)():
        return "skipped", "the card is not free: " + "; ".join(busy)
    model = min(installed, key=lambda one: one.size_bytes)
    asked = {"models": [str(model.path)], "task": TASK, "project": str(run.folder / "work"), "edit": False, "kind": "check",
             "name": "daily-check", "max_turns": 0, "no_review": True, "hours": TASK_HOURS}
    return execute._one_agent_task(run, asked, str(model.path), f"daily-check-{run.job['id'][-4:]}-{step['n']}")


# -- the definitions and what the device does with them ----------------------------------------------------------------------

RUNNERS: dict[str, Callable[[Any, dict[str, Any]], Result]] = {
    "free-card": lambda run, _step: free_card(run=run),
    "agent-round-trip": agent_round_trip,
    "host-runtime": lambda _run, _step: host_runtime(),
    "app-answers": lambda _run, _step: app_answers(),
    "test-hygiene": lambda run, _step: test_hygiene(run=run),
}
CHECKS: tuple[Check, ...] = tuple(Check(name, flow, job, alone, RUNNERS[name]) for name, flow, job, alone in daily_checks.DEFINITIONS)
report = daily_checks.report


def names() -> tuple[str, ...]:
    return tuple(one.name for one in CHECKS)


def step(run_: Any, step_: dict[str, Any]) -> Result:
    """The step's check, answered and said in the job's log: a check that cannot be made fails with why, never with a traceback."""
    one = next(each for each in CHECKS if each.name == step_["check"])
    run_.say(f"check {one.name}")
    try:
        state, why = one.run(run_, step_)
    except (OSError, ValueError, RuntimeError, ImportError) as error:
        state, why = "failed", f"the check could not be made: {type(error).__name__}: {error}"
    run_.say(f"{one.name}: {state}" + (f": {why}" if why else ""))
    return state, why
