"""A backlog job posted to the board: the job file says what the work is, and the board's work request says who asked for it and who works it.

A ready job is posted once, by the runner's own session on the board of the release (`backlog_keep.runner_session`): its requester is the
lead that released the runner, its claimant the runner's session. The same source key from the same session names the same request, so a runner
that starts again posts nothing twice. What the board shows of a job is its title, the check its work must pass and the pointer back to its file;
the work itself (its brief, its read and write sets) stays in the file the project holds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from poolhouse import backlog
from poolhouse.board import public
from poolhouse.board.session import Session

__all__ = ["post", "source_key"]

TITLE = 200
CRITERION = 500
DESCRIPTION = 20000
"""The bounds the board puts on a work request."""


def source_key(spec: backlog.Spec) -> str:
    """The name under which a job is posted, one request a job."""
    return f"backlog:{spec.id}"


def post(session: Session, release: dict[str, Any], root: Path, spec: backlog.Spec) -> dict[str, str]:
    """Post ``spec`` to the board of ``session`` and say whose it is: ``task`` (the board's id for it), ``requester`` (the lead that released the
    runner) and ``claimant`` (the session that works it)."""
    made = public.Board(session).add_task(
        spec.title[:TITLE], [f"`{spec.check}` passes on the work, and the work stays within {', '.join(spec.write)}"[:CRITERION]],
        description=f"{backlog.FOLDER}/{spec.id}.toml in {root.name}: {spec.row}"[:DESCRIPTION], source_key=source_key(spec))
    return {"task": made.ref, "requester": str(release.get("lead") or ""), "claimant": str(session.named)}
