"""What the daily checks of the core flows are, and what each last came to (`poolhouse.schedule.checks` runs them).

Kept apart from the checks themselves so the app's routes, which sit below the scheduler, can list the answers.
"""

from __future__ import annotations

from typing import Any

from poolhouse import caller, jobs, schedule_record as record

__all__ = ["DEFINITIONS", "FEATURE", "OFF", "WHO", "job_name", "names_in", "reaped", "report"]

FEATURE = "daily-checks"
"""The feature (`poolhouse.features`) that is on until the owner turns it off: the device installs the daily jobs only while it is on."""
WHO = "Poolhouse (the daily checks)"
OFF = "Poolhouse: the daily-checks setting is off"
"""What the cancel of a daily job says when the setting ended it, so a person's cancel can be told from it."""

DEFINITIONS: tuple[tuple[str, str, str, bool], ...] = (
    ("free-card", "Free the graphics card", "card", True),
    ("agent-round-trip", "A local agent job round trip", "card", False),
    ("host-runtime", "The installed host follows the selected runtime", "core", False),
    ("app-answers", "The app answers and its log has no traceback", "core", False),
    ("kill-helper", "The helper that ends a run's processes leaves the others alone", "core", False),
    ("no-stale-processes", "No process outlives its owner or runs from an older runtime", "core", False),
    ("local-compute-used", "The owner's local compute works on the repository's code", "compute", False),
    ("branches-tidied", "Merged and abandoned branches and worktrees are cleaned up", "core", False),
)
"""Each check: its name, the flow it proves in the words the app shows, the job file that holds it (`daily/NAME.job`) and whether it
needs the device to itself."""


def job_name(job: str) -> str:
    return f"daily-{job}-checks"


def names_in(job: str) -> list[str]:
    """The checks the shipped file ``job`` holds, in order."""
    return [name for name, _flow, held, _alone in DEFINITIONS if held == job]


def reaped(most: int = 20, *, since: float = 0.0) -> list[dict[str, Any]]:
    """The leftover processes the device stopped since ``since`` (`poolhouse.strays`), newest first: when, its pid and program, and why."""
    return [{"at": record.when(row["at"]), "pid": row.get("pid"), "program": str(row.get("program") or ""), "why": str(row.get("why") or "")}
            for row in reversed(caller.recent("process.reap", most)) if row["at"] >= since]


def report() -> list[dict[str, Any]]:
    """What each check last came to, for the app: ``pass``, ``fail``, ``skipped`` or ``pending`` (not run yet), and why. A run that
    was missed, or whose process ended first, is a skip or a failure of each of its checks, with the run's reason."""
    mark = {"ok": "pass", "failed": "fail", "skipped": "skipped"}
    daily = sorted((one for one in record.jobs() if one.every), key=lambda one: one.created)
    out = []
    for name, flow, job_file, _alone in DEFINITIONS:
        held = [one for one in daily if one.name == job_name(job_file) and one.by.get("who") == WHO
                and [step.get("check") for step in one.steps] == names_in(job_file)]
        row = {"name": name, "flow": flow, "state": "pending", "why": "has not run yet", "at": ""}
        if held:
            job = held[-1]
            at = names_in(job_file).index(name)
            now = record.results(job.current)
            if job.state == "running" and at < len(now) and now[at]["state"] == "running":
                row.update(state="running", why="running now")
            for past in reversed(job.history):
                done = record.results(past)
                if at < len(done) and done[at]["state"] in mark:
                    row.update(state=mark[done[at]["state"]], why=done[at]["why"], at=record.when(jobs.epoch(past.ended)))
                elif past.reason.startswith(record.MISSED):
                    row.update(state="skipped", why=f"the run was missed: {past.reason.removeprefix(record.MISSED)}",
                               at=record.when(record.due(past)))
                elif past.outcome != "done":
                    row.update(state="fail", why=f"the run {past.outcome} before this check: {past.reason or 'its process ended'}",
                               at=record.when(jobs.epoch(past.ended)))
                break
            if row["state"] == "pending":
                row["why"] = f"has not run yet; due {record.when(job.at)}"
        out.append(row)
    return out
