"""The automatic rule for an agent that merges into a protected branch: allowed when the commit it would publish has a standing
independent land-review accept on the board and no reject, and the checkout is clean; refused at once with the reason otherwise.

A pull request into the development branch is not judged here: GitHub requires its checks and the `lead-review` commit status
that `scripts/lead-review` sets, and the guard asks only which branch it targets (`poolhouse.worktreerules.release_refusal`).

Nothing waits for a person. A process with no agent marker is not asked at all (`poolhouse.caller`).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from poolhouse import caller, runtime_git
from poolhouse.board import client as board_client, session as board_session
from poolhouse.workspace import landing

__all__ = ["REVIEW_STATUS", "pull_request", "refusal"]

TIMEOUT_S = 15
REVIEW_STATUS = "lead-review"
"""The commit status that records the review of a pull request's head, and the check the development branch requires."""


def pull_request(cwd: str, number: str, *fields: str) -> dict[str, Any]:
    """What `gh pr view` says of the pull request ``number`` of the repository at ``cwd``; OSError or ValueError when it cannot say."""
    try:
        done = subprocess.run(["gh", "pr", "view", number, "--json", ",".join(fields)], cwd=cwd, capture_output=True, encoding="utf-8",
                              timeout=TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise OSError(f"gh did not answer in {TIMEOUT_S} s") from None
    if done.returncode:
        raise OSError((done.stderr.strip() or "gh could not read the pull request").splitlines()[0])
    found = json.loads(done.stdout)
    if not isinstance(found, dict):
        raise ValueError("gh did not describe a pull request")
    return found


def refusal(cwd: str, environ: dict[str, str] | None = None, commit: str = "") -> str:
    """Why an agent may not merge into a protected branch from ``cwd``, or an empty string when it may. ``commit`` is the commit a push
    publishes (the pre-push hook names it); without it, the checkout's HEAD is."""
    if not caller.marked(environ):
        return ""
    where = cwd or str(Path.cwd())
    checkout = {"env": runtime_git.environment(account=True), "timeout": TIMEOUT_S}
    named = runtime_git.run(where, "rev-parse", "--verify", f"{commit or 'HEAD'}^{{commit}}", **checkout)
    head = named.stdout.strip()
    if named.returncode or not head:
        return f"git cannot name the commit that would be published ({named.stderr.strip() or f'git ended with status {named.returncode}'})"
    status = runtime_git.run(where, "status", "--porcelain", **checkout)
    if status.returncode:
        return f"git cannot say whether the checkout is clean ({status.stderr.strip() or f'git ended with status {status.returncode}'})"
    if status.stdout.strip():
        return f"the checkout has uncommitted changes, so {head[:7]} is not what would be published"
    try:
        client = board_client.Client(autostart=False)
        session = board_session.connect(cwd=Path(where), client=client)
        found = landing.accepts(session, head)
        why = landing.standing(session, found)
    except (board_client.NodeError, OSError, ValueError, KeyError, TypeError) as exc:
        return f"no land-review for {head[:7]} could be read ({type(exc).__name__}: {exc}); a reviewer's accept is what releases it"
    return f"{head[:7]}: {why}" if why else ""
