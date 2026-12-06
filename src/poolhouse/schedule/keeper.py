"""What the device's long-lived host does for scheduled jobs with no session open: it installs the daily checks of the core flows
(`poolhouse.schedule.checks`) as jobs, and keeps a process for every job that has not ended (`poolhouse.schedule.spawn.ensure`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from poolhouse import daily_checks
from poolhouse.log import say, warn
from poolhouse.schedule import checks, cli, spawn, steps, who

__all__ = ["install", "keep"]


def install(*, begin: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    """Schedule each shipped daily job that is not waiting now (or whose checks the shipped file has changed), to repeat every day
    from now, as the device itself: nobody is asked and no session is needed. Returns the jobs made; nothing from a sandbox."""
    if why := who.refused_here():
        say(f"the daily checks are not installed from here: {why}")
        return []
    made = []
    for file in sorted(checks.DAILY.glob("*.job")):
        name, wanted = daily_checks.job_name(file.stem), [step["check"] for step in steps.parse(file.read_text(encoding="utf-8"), base=checks.DAILY)]
        if any([step.get("check") for step in one["steps"]] == wanted for one in cli.named(name, str(checks.DAILY.resolve()))):
            continue
        now = time.time()
        try:
            made.append(cli.add_job(file, cli.Asked(now, now + checks.WINDOW_S, name=name, every=checks.EVERY_S), identity=checks.BY, cwd=checks.DAILY,
                                    begin=begin or spawn.begin))
        except ValueError as why:
            say(f"the daily checks {name} could not be scheduled: {why}")
    return made


def keep(every: float = spawn.KEEP_S, rounds: int = 0) -> threading.Thread:
    """Start, from the device's own long-lived host, a thread that installs the daily checks and runs `spawn.ensure` now and every
    ``every`` seconds (``rounds`` times, or for as long as the host runs when 0): a job whose process is gone, as after a restart,
    is started again with no session open, and a daily job that was cancelled or changed comes back."""
    def loop() -> None:
        seen = 0
        while not rounds or seen < rounds:
            seen += 1
            try:
                install()
                spawn.ensure()
            except (OSError, ValueError, RuntimeError) as why:
                warn(f"scheduled jobs could not be looked after: {why}")
            time.sleep(every)

    thread = threading.Thread(target=loop, daemon=True, name="scheduled-jobs")
    thread.start()
    return thread
