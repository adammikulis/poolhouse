"""Follow the development branch with one refresh: one build in flight, and after it only the newest tip.

A refresh that finds a build running exits; the running one looks at the tip when it ends and builds the newest. No clock
decides when a build starts.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from poolhouse import runtime_deploy

MAX_ROUNDS = 8  # builds one refresh makes before it leaves the rest of a long burst to the next trigger
LOG_CAP = 262144  # bytes of ensure.log before it is emptied in place

Retarget = Callable[[], runtime_deploy.Plan | None]


def following(plan: runtime_deploy.Plan, retarget: Retarget,
              run: Callable[[runtime_deploy.Plan], runtime_deploy.Outcome]) -> runtime_deploy.Outcome:
    """Run `plan`; while `retarget` names a newer tip after a run that did not fail, run that one. Commits in between are never built."""
    outcome = runtime_deploy.Outcome("current")
    for _ in range(MAX_ROUNDS):
        outcome = run(plan)
        if not outcome.ok:
            break
        newer = retarget()
        if newer is None or newer.commit == plan.commit:
            break
        plan = newer
    return outcome


def rotate(log: Path, cap: int = LOG_CAP) -> bool:
    """Empty a log past `cap` bytes in place; nothing is written, and appenders carry on."""
    try:
        if log.stat().st_size <= cap:
            return False
    except OSError:
        return False
    os.truncate(log, 0)
    return True
