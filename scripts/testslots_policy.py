"""Admission policy for the test broker: shortest estimated work first, with aging so no request and no run waits forever."""
from __future__ import annotations

import contextlib
import os
import sys

INTERACTIVE = "interactive"
BACKGROUND = "background"
CLASSES = (INTERACTIVE, BACKGROUND)
VERSION = 2
BACKFILLS = 2
"""How many later requests may take idle capacity ahead of a head request that does not fit before the head holds it back."""
BACKFILL_WAIT_S = 30.0
"""How long a head request waits before it holds idle capacity back from later requests."""
BACKGROUND_MAX_WAIT_S = 600.0
UNKNOWN_BACKGROUND_S = 180.0
LOW_NICE = 10
"""The niceness of everything a test run starts (POSIX); on Windows it is the below-normal priority class."""


def max_wait() -> float:
    """Seconds a request waits before it is granted ahead of the ordering (DEV_TEST_BACKGROUND_WAIT_S)."""
    raw = os.environ.get("DEV_TEST_BACKGROUND_WAIT_S", "")
    return float(raw) if raw.replace(".", "", 1).isdigit() else BACKGROUND_MAX_WAIT_S


def backfill_wait() -> float:
    """Seconds a head request waits before later requests stop taking idle capacity ahead of it (DEV_TEST_BACKFILL_WAIT_S)."""
    raw = os.environ.get("DEV_TEST_BACKFILL_WAIT_S", "")
    return float(raw) if raw.replace(".", "", 1).isdigit() else BACKFILL_WAIT_S


def reserved(head: dict, now: float) -> bool:
    """Whether a head request that does not fit holds idle capacity back: after ``BACKFILLS`` later requests passed it or ``backfill_wait`` seconds."""
    return head.get("backfills", 0) >= BACKFILLS or now - float(head.get("since", now)) > backfill_wait()


def run_class(data: dict) -> str:
    """The class recorded in a lease record; records without one are interactive."""
    return BACKGROUND if data.get("class") == BACKGROUND else INTERACTIVE


def environment_class(environment: dict) -> str:
    """The class a run's environment (DEV_TEST_CLASS) asks for."""
    return run_class({"class": environment.get("DEV_TEST_CLASS")})


def has_legacy(slots: list) -> bool:
    """Whether a live lease predates this policy; while one is queued or running every lease keeps arrival order."""
    return any(int(slot.data.get("version", 1)) < VERSION for slot in slots)


def estimate(data: dict) -> float:
    """Estimated work in seconds; a record without one counts as 0 when interactive and 180 when background."""
    value = data.get("estimate", data.get("estimate_s"))
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0 if run_class(data) == INTERACTIVE else UNKNOWN_BACKGROUND_S


def carried(data: dict, run_waited: float) -> float:
    """The estimate a request is published with: its run's, counted for at most ``max_wait`` seconds, less what the run has waited.

    A run asks once for each test, so its waiting is carried from request to request: shorter runs pass a long one for no
    longer than that in all. The result orders the request and never makes it aged by itself."""
    return max(0.0, min(estimate(data), max_wait()) - run_waited)


def aged(data: dict, now: float) -> bool:
    """Whether a request has waited past the bound."""
    return now - float(data.get("since", now)) > max_wait()


def sort_key(data: dict, now: float) -> tuple:
    """Queue order: aged requests first by arrival, then by estimated work less the seconds waited."""
    since = float(data.get("since", now))
    return (0, since) if aged(data, now) else (1, estimate(data) - (now - since))


def order(waiting: list, now: float) -> list:
    """Waiting slots in grant order."""
    return sorted(waiting, key=lambda slot: (sort_key(slot.data, now), slot.path))


def lower_priority() -> None:
    """Lower this process's CPU priority, which every process it starts from here on inherits: tests, builds and browsers.

    The one rule for a test run, whatever its admission class: it yields the processor to what the person at the computer is
    doing, and runs at full speed when nothing else wants it. Never macOS background QoS (`taskpolicy -b`), which keeps work on
    the efficiency cores even when the others are idle. A process already lower is left as it is."""
    if sys.platform == "win32":
        import psutil
        me = psutil.Process()
        if me.nice() not in (psutil.BELOW_NORMAL_PRIORITY_CLASS, psutil.IDLE_PRIORITY_CLASS):
            me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)    # a child without a class of its own gets this one
    elif os.getpriority(os.PRIO_PROCESS, 0) < LOW_NICE:
        with contextlib.suppress(OSError):
            os.setpriority(os.PRIO_PROCESS, 0, LOW_NICE)
