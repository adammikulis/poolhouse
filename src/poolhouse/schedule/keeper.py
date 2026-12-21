"""What the device's long-lived host does for jobs with a schedule with no session open: it installs the daily checks of the core flows
(`poolhouse.schedule.checks`) as jobs, and keeps a process for every job that has not ended (`poolhouse.schedule.spawn.ensure`).

The owner decides whether the daily checks exist: the feature `daily-checks` (`poolhouse features disable daily-checks`, or the app's
Settings) is on until it is turned off. While it is on, a daily job that a person cancelled stays cancelled; turning it off ends and
removes them, and turning it on again installs them afresh. The record of ended jobs is kept to a bounded number, and a job that no
process could take is not made again at once.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import daily_checks, features, schedule_record as record
from poolhouse.log import say, warn
from poolhouse.schedule import checks, cli, spawn, steps, who

__all__ = ["BACKOFF_MAX_S", "BACKOFF_S", "install", "keep"]

BACKOFF_S = 300.0
BACKOFF_MAX_S = 6 * 3600.0
"""After a daily job that no process could take, the next try waits this long, doubling for each failure in a row up to the most."""


def _shipped(folder: Path) -> list[tuple[Path, str, list[str]]]:
    """Each daily job file with its job's name and the checks it holds; a line that is not `check NAME` is refused, since a daily job
    runs as the device with nobody to ask."""
    out = []
    for file in sorted(folder.glob("*.job")):
        found = steps.parse(file.read_text(encoding="utf-8"), base=folder)
        if odd := sorted({step["kind"] for step in found} - {"check"}):
            raise ValueError(f"{file.name} holds {', '.join(odd)}: a daily job holds `check NAME` lines and nothing else")
        out.append((file, daily_checks.job_name(file.stem), [step["check"] for step in found]))
    return out


def _wait(mine: list[dict[str, Any]]) -> float:
    """When the next try may be made after the jobs that no process took (the newest ones, in a row): the end of the last one plus a
    wait that doubles for each."""
    failed = 0
    for one in reversed(mine):
        if one["state"] == "failed" and str(one.get("why") or "").startswith("no process took"):
            failed += 1
        else:
            break
    if not failed:
        return 0.0
    return float(mine[-1].get("ended") or 0.0) + min(BACKOFF_MAX_S, BACKOFF_S * 2 ** (failed - 1))


def _a_persons(job: dict[str, Any]) -> bool:
    """Whether ``job`` was cancelled by someone other than Poolhouse: the setting going off, or a newer daily job replacing it."""
    by = str((job.get("cancel") or {}).get("by") or "")
    return job["state"] == "cancelled" and by != daily_checks.OFF and not by.startswith(daily_checks.WHO)


def _only(kept: str, mine: list[dict[str, Any]]) -> None:
    """Cancel every job of ``mine`` that waits except ``kept``: each runtime ships the job files in a folder of its own, so an update leaves
    the job an earlier one installed."""
    for one in mine:
        if one["state"] == "waiting" and one["id"] != kept:
            record.cancel(one["id"], f"{daily_checks.WHO}, replaced by {kept or 'the one a person cancelled'}")


def install(*, begin: Callable[[str], None] | None = None, folder: Path | None = None, now: Callable[[], float] = time.time,
            ) -> list[dict[str, Any]]:
    """Make the daily jobs what the feature `daily-checks` says, as the device itself, never from a sandbox. On: each shipped job has one
    that repeats daily, whichever runtime installed it, except one a person cancelled and one no process could take a moment ago. Off:
    each is cancelled and its record removed once it has ended. Returns the jobs made."""
    where = (folder or checks.DAILY).resolve()
    wanted = _shipped(where)
    if why := who.refused_here():
        say(f"the daily checks are not installed from here: {why}")
        return []
    on = features.enabled(daily_checks.FEATURE)
    jobs = record.jobs()
    made = []
    for file, name, names in wanted:
        mine = [one for one in jobs if one.get("name") == name and one.get("every")
                and (one.get("by") or {}).get("who") == checks.BY["who"]]   # a job somebody else made under its name is not it
        if not on:
            for one in mine:
                if one["state"] not in record.ENDED:
                    record.cancel(one["id"], daily_checks.OFF)
                else:
                    record.delete(one["id"])
            continue
        newest = mine[-1] if mine else None
        if newest and newest["state"] not in record.ENDED and [step.get("check") for step in newest["steps"]] == names:
            _only(newest["id"], mine)
            continue
        if newest and _a_persons(newest):   # it stays cancelled while the setting is on
            _only("", mine)
            continue
        if now() < _wait(mine):
            continue
        at = now()
        try:
            made.append(cli.add_job(file, cli.Asked(at, at + checks.WINDOW_S, name=name, every=checks.EVERY_S), identity=checks.BY,
                                    cwd=where, begin=begin or spawn.begin))
        except ValueError as why:
            say(f"the daily checks {name} could not be scheduled: {why}")
        else:
            _only(made[-1]["id"], mine)
    return made


def keep(every: float = spawn.KEEP_S, rounds: int = 0) -> threading.Thread:
    """Start, from the device's own long-lived host, a thread that installs the daily checks, prunes the record of ended jobs and runs
    `spawn.ensure` now and every ``every`` seconds (``rounds`` times, or for as long as the host runs when 0): a job whose process is
    gone, as after a restart, is started again with no session open."""
    def loop() -> None:
        seen = 0
        while not rounds or seen < rounds:
            seen += 1
            try:
                install()
                record.prune(unsent_days=spawn.NOTICE_DAYS)
                spawn.ensure()
            except (OSError, ValueError, RuntimeError) as why:
                warn(f"jobs with a schedule could not be looked after: {why}")
            time.sleep(every)

    thread = threading.Thread(target=loop, daemon=True, name="schedules")
    thread.start()
    return thread
