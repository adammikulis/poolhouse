"""The service manager that owns the daemon on this machine, and handing a replacement daemon back to it.

The daemon of a login install (`autostart` apply, recorded in the home's install ledger) is the job of launchd (macOS) or the logon
scheduled task (Windows). When it is replaced, the old
process stops and exits 0, which neither manager restarts, so a successor started by the launcher would run outside the job: a
crash of it would stay down until the next login, and the manager's own start would find "another daemon already runs". The
successor is therefore started by the manager: `kickstart` of the launchd job, `/Run` of the task. Both leave a unit that is still
running as it is, so asking again until the daemon answers covers the moment the old process is still closing its stores. Only the
daemon the unit itself starts (its port and the app's state root) is handed back; any other daemon is started by its launcher.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from poolhouse import spawned

from . import autostart_ledger
from .autostart_backends import Backend, backend_for, run
from .autostart_manifest import DAEMON_PORT, ROLE_INFO
from .runtime_paths import default_root

__all__ = ["Service", "Timing", "hand_back", "unit_for"]

ROLE = "pool-daemon"
UNIT_PLATFORMS = ("darwin", "win32")
ASK_AGAIN_S = 3.0
"""How long the manager is given to bring the daemon up before it is asked to start it again."""
WAIT_S = 120.0

Runner = Callable[[list[str]], tuple[int, str]]


@dataclass(frozen=True, slots=True)
class Service:
    """One loaded unit of the service manager that starts the daemon."""

    backend: Backend
    label: str

    def start(self) -> bool:
        """Whether the manager accepted the start; one that is running already is accepted and left as it is."""
        return self.backend.runner(self.backend.unit_start(self.label))[0] == 0


def unit_for(port: int, root: Path, *, platform: str | None = None, runner: Runner | None = None) -> Service | None:
    """The unit this home installed to start the daemon of ``root`` on ``port`` (its install ledger names it), when the manager has it
    loaded; None for a daemon the unit does not start (another port or state root, a machine or home with no login install)."""
    chosen = platform or sys.platform
    if chosen not in UNIT_PLATFORMS or port != DAEMON_PORT or root.resolve() != default_root().resolve():
        return None
    row = autostart_ledger.read()["installed"].get(ROLE)
    if not isinstance(row, dict) or row.get("scope") != "user" or row.get("platform") != chosen:
        return None
    label = str((row.get("role") or {}).get("label") or ROLE_INFO[ROLE]["label"])
    backend = backend_for(chosen, "user", runner or run)
    return Service(backend, label) if backend.runner(backend.unit_probe(label))[0] == 0 else None


class Timing(NamedTuple):
    """How long `hand_back` waits, how often it asks the manager again, and the clock it reads (a test replaces the clock)."""

    wait_s: float = WAIT_S
    ask_again_s: float = ASK_AGAIN_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


def hand_back(service: Service, probe: Callable[[], dict | None], timing: Timing = Timing()) -> dict | None:  # noqa: B008 - immutable
    """Have the manager start the daemon and return its health once it answers; None when the manager refuses to start it (the caller
    starts it); `spawned.StartFailed` of kind ``timeout`` when nothing answers within ``timing.wait_s``."""
    if not service.start():
        return None
    deadline, asked = timing.clock() + timing.wait_s, timing.clock()
    while True:
        if (said := probe()) is not None:
            return said
        if timing.clock() >= deadline:
            raise spawned.StartFailed(f"the daemon started by {service.label} has not answered within {timing.wait_s:.0f}s", "timeout")
        timing.sleep(0.5)
        if timing.clock() - asked >= timing.ask_again_s:
            asked = timing.clock()
            service.start()
