"""The service manager that owns the daemon on this machine, and handing a replacement daemon back to it.

The daemon of a login install (`autostart` apply, recorded in the home's install ledger) is the job of launchd (macOS) or the logon
scheduled task (Windows). When it is replaced, the old process stops and exits 0, which neither manager restarts, so a successor
started by the launcher would run outside the job: a crash of it would stay down until the next login, and the manager's own start
would find "another daemon already runs". The successor is therefore started by the manager: `kickstart` of the launchd job, `/Run`
of the task. Both leave a unit that is still running as it is, so asking again until the daemon answers covers the moment the old
process is still closing its stores. A successor that the manager starts and that ends again without answering is not waited for:
the caller restores the daemon it replaced.

Only a daemon the unit itself started is handed back: the unit passes nothing but its port, so replacing a daemon started by hand
with `--lan`, `--slots` or a module run would silently drop what it was started with. That daemon is started by its launcher.
"""

from __future__ import annotations

import csv
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from poolhouse import spawned

from . import autostart_ledger
from .autostart_backends import Backend, backend_for, run
from .autostart_manifest import DAEMON_PORT, ROLE_INFO
from .runtime_paths import default_root

__all__ = ["Service", "Timing", "hand_back", "started_by_unit", "unit_for"]

ROLE = "pool-daemon"
UNIT_PLATFORMS = ("darwin", "win32")
ASK_AGAIN_S = 3.0
"""How long the manager is given to bring the daemon up before it is asked to start it again."""
WAIT_S = 120.0
EXITED_STRIKES = 3
"""How many starts in a row that were accepted and left the unit not running (each a successor that ended at once) are a failure."""
TASK_RUNNING = "267009"
"""The Last Result the Task Scheduler shows for a task that is running (SCHED_S_TASK_RUNNING, the same in every language)."""

Runner = Callable[[list[str]], tuple[int, str]]


class Timing(NamedTuple):
    """How long `hand_back` waits, how often it asks the manager again, and the clock it reads (a test replaces the clock)."""

    wait_s: float = WAIT_S
    ask_again_s: float = ASK_AGAIN_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True, slots=True)
class Service:
    """One loaded unit of the service manager that starts the daemon."""

    backend: Backend
    label: str
    timing: Timing = field(default_factory=Timing)

    def start(self) -> bool:
        """Whether the manager accepted the start; one that is running already is accepted and left as it is."""
        return self.backend.runner(self.backend.unit_start(self.label))[0] == 0

    def running(self) -> bool | None:
        """Whether the unit has a process now; None when the manager does not say."""
        code, out = self.backend.runner(self.backend.unit_state(self.label))
        if code != 0:
            return None
        if self.backend.platform == "darwin":
            found = re.search(r"^\s*state = (.+)$", out, re.MULTILINE)
            return found.group(1).strip() == "running" if found else None
        try:
            row = next(csv.reader(out.splitlines()))
        except (StopIteration, csv.Error):
            return None
        return row[6] == TASK_RUNNING if len(row) > 6 else None


def started_by_unit(launch: list[str] | None) -> bool:
    """Whether the daemon that recorded this launch command (`daemon_control.launch_of`) was started by the unit: its launcher and its
    port and nothing else, which is all the unit passes."""
    return (isinstance(launch, list) and len(launch) >= 2 and all(isinstance(word, str) for word in launch)
            and launch[-1] == f"--port={DAEMON_PORT}" and "-m" not in launch
            and re.split(r"[\\/]", launch[-2])[-1].removesuffix(".exe") == ROLE_INFO[ROLE]["launcher"])


def _label(chosen: str) -> str | None:
    """The label of the unit this home's install ledger names for the daemon on ``chosen``; None for a ledger that names none, or that
    is not what `autostart apply` writes (a malformed ledger owns nothing: it is never a reason to stop a replacement)."""
    try:
        row = autostart_ledger.read()["installed"].get(ROLE)
        label = ROLE_INFO[ROLE]["label"]
        return label if row["scope"] == "user" and row["platform"] == chosen and row["role"]["label"] == label else None
    except (AttributeError, KeyError, TypeError, ValueError, OSError):  # whatever shape the file has, it names no unit
        return None


def unit_for(port: int, root: Path, launch: list[str] | None, *, platform: str | None = None, runner: Runner | None = None) -> Service | None:
    """The unit this home installed to start the daemon of ``root`` on ``port``, when it is loaded and started the daemon that recorded
    ``launch``; None for a daemon the unit does not start (another port or state root, one started by hand, a machine or home with no
    login install). Asked before the daemon is told to stop, so a refusal leaves nothing half done."""
    chosen = platform or sys.platform
    if chosen not in UNIT_PLATFORMS or port != DAEMON_PORT or root.resolve() != default_root().resolve() or not started_by_unit(launch):
        return None
    if (label := _label(chosen)) is None:
        return None
    backend = backend_for(chosen, "user", runner or run)
    return Service(backend, label) if backend.runner(backend.unit_probe(label))[0] == 0 else None


def hand_back(service: Service, probe: Callable[[], dict | None]) -> dict | None:
    """Have the manager start the daemon and return its health once it answers; None when the manager refuses to start it (the caller
    starts it). `spawned.StartFailed` of kind ``exited`` when the manager starts it and it is gone again, each time, without
    answering (the unit crash-loops), and of kind ``timeout`` when it runs and has not answered in ``wait_s``."""
    if not service.start():
        return None
    timing = service.timing
    deadline, asked, strikes = timing.clock() + timing.wait_s, timing.clock(), 0
    while True:
        if (said := probe()) is not None:
            return said
        if timing.clock() >= deadline:
            if service.running() is False:
                raise spawned.StartFailed(f"the daemon started by {service.label} ended without answering", "exited")
            raise spawned.StartFailed(f"the daemon started by {service.label} has not answered within {timing.wait_s:.0f}s", "timeout")
        timing.sleep(0.5)
        if timing.clock() - asked >= timing.ask_again_s:
            asked = timing.clock()
            if service.start():
                strikes = strikes + 1 if service.running() is False else 0
            if strikes >= EXITED_STRIKES:
                raise spawned.StartFailed(f"the daemon started by {service.label} ended without answering {strikes} times in a row", "exited")
