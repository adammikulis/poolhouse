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
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from poolhouse import spawned

from . import autostart_ledger, autostart_units
from .autostart_backends import Backend, backend_for, run
from .autostart_manifest import DAEMON_PORT, ROLE_INFO, ManifestError, parse_role
from .runtime_paths import default_root

__all__ = ["Replaced", "Service", "Timing", "hand_back", "installed", "started_by_unit", "unit_for"]

ROLE = "pool-daemon"
UNIT_PLATFORMS = ("darwin", "win32")
ASK_AGAIN_S = 3.0
"""How long the manager is given to bring the daemon up before it is asked to start it again."""
WAIT_S = 120.0
EXITED_STRIKES = 3
"""How many starts in a row that were accepted and left the unit not running (each a successor that ended at once) are a failure."""
TASK_RUNNING = "267009"
"""The Last Result the Task Scheduler shows for a task that is running (SCHED_S_TASK_RUNNING, the same in every language)."""
TASK_TERMINATED = "267014"
"""The Last Result of a task a person ended (SCHED_S_TASK_TERMINATED)."""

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
        if self.backend.platform == "darwin":
            code, out = self.backend.runner(self.backend.unit_state(self.label))
            found = re.search(r"^\s*state = (.+)$", out, re.MULTILINE) if code == 0 else None
            return found.group(1).strip() == "running" if found else None
        result = self._last_result()
        return None if result is None else result == TASK_RUNNING

    def allow_battery(self) -> bool:
        """Register a Windows task that still stops, or will not start, on battery again, from the install ledger's role with both
        settings off; whether it did. A task a person disabled is left as it is."""
        if self.backend.platform != "win32":
            return False
        task = self._task()
        if not task or _disabled(task) or all(f"<{name}>false</{name}>" in task for name in autostart_units.BATTERY_SETTINGS):
            return False
        try:
            row = autostart_ledger.read()["installed"][ROLE]
            role = parse_role(row["role"])
            unit = autostart_units.render(role, "win32", row["scope"], "current")["task"]   # any user name: the current account's
            with tempfile.TemporaryDirectory(prefix="poolhouse-task-") as folder:
                (Path(folder) / role.units[0].name).write_bytes(unit)
                return self.backend.runner(self.backend.load(role, Path(folder))[0])[0] == 0
        except (KeyError, TypeError, ManifestError, OSError):
            return False

    def _task(self) -> str:
        """The registered Windows task's definition, or "" when the scheduler does not give one."""
        code, out = self.backend.runner(["schtasks", "/Query", "/TN", self.label, "/XML"])
        task = out.replace("\x00", "")
        return task if code == 0 and "<Task" in task else ""

    def stopped_on_purpose(self) -> bool:
        """Whether a person ended or disabled the unit, which nothing automatic undoes. Windows only: a launchd job a person stops is
        unloaded, which leaves no unit to start."""
        return self.backend.platform == "win32" and (self._last_result() == TASK_TERMINATED or _disabled(self._task()))

    def _last_result(self) -> str | None:
        code, out = self.backend.runner(self.backend.unit_state(self.label))
        if code != 0:
            return None
        try:
            row = next(csv.reader(out.splitlines()))
        except (StopIteration, csv.Error):
            return None
        return row[6] if len(row) > 6 else None


def _disabled(task: str) -> bool:
    return re.search(r"<Settings>(?:(?!</Settings>).)*<Enabled>false</Enabled>", task, re.DOTALL) is not None


class Replaced(NamedTuple):
    """The daemon about to be replaced, as far as it can be told: where it runs, how it recorded that it was started (``launch``,
    `daemon_control.launch_of`; None when no record can be read, as on Windows, where the daemon is in WSL), and ``flags``, what the
    replacement would be started with (given only where there is no record to read)."""

    port: int
    root: Path
    launch: list[str] | None
    flags: list[str] | None = None


def _program(word: str) -> str:
    return re.split(r"[\\/]", word)[-1].removesuffix(".exe")


def started_by_unit(replaced: Replaced, argv: list[str]) -> bool:
    """Whether the daemon was started by the unit whose recorded ``argv`` (its launcher, then its options: the port, and any `--slots`,
    `--label` or `--report`) is given: its recorded launch is that launcher and exactly those options, which the launcher runs as
    `python -I -c "...from poolhouse.cli.daemon import main..." <options>`, or the launcher itself. A daemon started by hand (a module
    run, other options) is not: the unit would start it with options it never had. Where there is no record (Windows), the options
    the replacement is to start with must be the unit's."""
    wanted = argv[1:]
    launch = replaced.launch
    if launch is None:
        return replaced.flags is not None and sorted(replaced.flags) == sorted(wanted)
    if not isinstance(launch, list) or not all(isinstance(word, str) for word in launch):
        return False
    if "-c" in launch:
        i = launch.index("-c")
        code = f"import sys;sys.argv[0]={ROLE_INFO[ROLE]['launcher']!r};from poolhouse.cli.daemon import main;sys.exit(main())"
        return launch[i + 1:i + 2] == [code] and launch[i + 2:] == wanted and "-m" not in launch[:i]
    n = len(argv)
    return len(launch) >= n and _program(launch[-n]) == _program(argv[0]) and launch[-n + 1:] == wanted and "-m" not in launch[:-n]


def _unit(chosen: str) -> tuple[str, list[str]] | None:
    """The label and recorded argv of the unit this home's install ledger names for the daemon on ``chosen``; None for a ledger that
    names none, or that is not what `autostart apply` writes (a malformed ledger owns nothing: it is never a reason to stop a
    replacement)."""
    try:
        row = autostart_ledger.read()["installed"].get(ROLE)
        label, argv = ROLE_INFO[ROLE]["label"], list(row["role"]["argv"])
        named = row["scope"] == "user" and row["platform"] == chosen and row["role"]["label"] == label
        listed = len(argv) >= 2 and all(isinstance(word, str) for word in argv) and f"--port={DAEMON_PORT}" in argv
        return (label, argv) if named and listed else None
    except (AttributeError, KeyError, TypeError, ValueError, OSError):  # whatever shape the file has, it names no unit
        return None


def _named(port: int, root: Path, platform: str | None) -> tuple[str, str, list[str]] | None:
    """The platform, label and recorded argv of the unit this home installed to start the daemon of ``root`` on ``port``; asks the
    service manager nothing."""
    chosen = platform or sys.platform
    if chosen not in UNIT_PLATFORMS or port != DAEMON_PORT or root.resolve() != default_root().resolve():
        return None
    unit = _unit(chosen)
    return None if unit is None else (chosen, *unit)


def _loaded(chosen: str, label: str, runner: Runner | None) -> Service | None:
    backend = backend_for(chosen, "user", runner or run)
    return Service(backend, label) if backend.runner(backend.unit_probe(label))[0] == 0 else None


def installed(port: int, root: Path, *, platform: str | None = None, runner: Runner | None = None) -> Service | None:
    """The unit that keeps the daemon of ``root`` on ``port`` running on this machine, when this home installed one and it is loaded."""
    found = _named(port, root, platform)
    return None if found is None else _loaded(found[0], found[1], runner)


def unit_for(replaced: Replaced, *, platform: str | None = None, runner: Runner | None = None) -> Service | None:
    """The unit this home installed to start the daemon ``replaced``, when it is loaded and started that daemon; None for a daemon the
    unit does not start (another port or state root, one started by hand, a machine or home with no login install). Asked before the
    daemon is told to stop, so a refusal leaves nothing half done."""
    found = _named(replaced.port, replaced.root, platform)
    return _loaded(found[0], found[1], runner) if found and started_by_unit(replaced, found[2]) else None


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
