"""Telling whoever scheduled a job how it ended: a workspace message to that session, from the schedule's own session.

A session that is gone, and a job a person scheduled in a terminal, are told in ``#announcements`` of the project's board. The
message is data like any other, nothing waits on an answer, and one that cannot be sent is tried again (`spawn.NOTICE_DAYS`).
"""

from __future__ import annotations

from poolhouse import daily_checks, jobs, node_health, schedule_record as record
from poolhouse.board import session as sessions
from poolhouse.board.client import Client, NodeError
from poolhouse.errors import Denied

__all__ = ["SENDER", "message", "send"]

SENDER = "schedule"
LIMIT = 900
SHORT = 190


def message(job: record.Record, run: jobs.Run | None = None, next_due: float = 0.0) -> str:
    """What ``run`` of ``job`` (the one in hand) came to, in one message; ``next_due`` when a job that repeats runs next."""
    run = run or job.current
    steps = record.results(run)
    tally = ", ".join(f"{sum(1 for one in steps if one['state'] == state)} {state}"
                      for state in ("ok", "failed", "skipped") if any(one["state"] == state for one in steps))
    name = f" ({job.name})" if job.name else ""
    said = f"Job with a schedule {job.id}{name}, due {record.when(record.due(run) if run else job.at)}, ended {run.outcome if run else job.state}"
    why = run.reason if run else job.why
    said += f": {why}" if why else ""
    said += f". Steps: {tally}" if tally else ""
    if next_due:
        said += (f". It repeats {record.period(job.every)}, next due {record.when(next_due)}; you are told again when what "
                 f"its runs come to changes")
    return f"{said}. `poolhouse schedule show {job.id}` shows it."[:LIMIT]


def send(job: record.Record, run: jobs.Run | None = None, next_due: float = 0.0, client: Client | None = None) -> str:
    """Send the notice of ``run`` of ``job``; "" once the node took it, else why it did not."""
    by = job.by
    board, agent = str(by.get("board") or ""), str(by.get("agent") or "")
    if not board and by.get("who") == daily_checks.WHO:
        return ""   # the device's own daily check has nobody to write to: the Scheduled page lists what each came to
    try:
        node = client or Client(node_health.default_state())
        if not board:
            return "no board is known for whoever scheduled it"
        made = sessions.register(node, board, sessions.Native("script", "python", SENDER))
        mine = sessions.Session(node, board, made.token, made.name)
        if agent:
            try:
                mine.post(agent, "note", message(job, run, next_due), subject="job with a schedule")
                return ""
            except (Denied, NodeError):
                pass  # the session is gone: said to everybody on the board instead
        said = f"{f'for {agent}: ' if agent else ''}{message(job, run, next_due)}".replace("\n", " ")
        mine.post("#announcements", "milestone", said[:SHORT], subject="milestone")
    except (Denied, NodeError, OSError, ValueError, KeyError) as why:
        return str(why)[:300] or type(why).__name__
    return ""
