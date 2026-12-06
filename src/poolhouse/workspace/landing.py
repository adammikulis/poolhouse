"""Reviews of commits, seen from a session.

A review is a board entry the node stamps with the reviewer's name and model. The node refuses to write one by a session that held the claim
on the branch named, or on any local branch of the project that carries the commit (its authors, judged when the review is written), and
answers which reviews of a commit stand for a caller (those of this device, none from the caller). "Independent" in the messages here means
only a session other than the author's own, with its own context window. This module holds which stamped standing counts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from poolhouse.board import person

if TYPE_CHECKING:
    from poolhouse.board.session import Session

__all__ = ["accepts", "rejected", "review", "standing", "trust"]

CAUSES = ("revoked", "forged")


def review(s: Session, branch: str, sha: str, verdict: str) -> dict[str, Any]:
    """Record a review of exactly ``sha`` under ``branch``; a session that held the claim on that branch or on a local branch that carries ``sha`` cannot."""
    return dict(s.call("land_review", branch=branch, sha=sha, verdict=verdict))


def accepts(s: Session, sha: str, branch: str = "", worktree: str = "") -> dict[str, Any]:
    """The reviews of ``sha`` under any branch name that stand for the caller (none from the caller), with the authors of record (``creators``) of
    ``branch``, of the branches that carry ``sha`` and of ``worktree`` as of now, and ``attributed``, false when no local branch of the project carries it."""
    return dict(s.call("land_accepts", sha=sha, branch=branch, worktree=worktree))


def trust(s: Session, device: str, trusted: bool = True) -> dict[str, Any]:
    """Count (or stop counting) the tasks and grants of another device of the pool, by its certificate fingerprint.

    Authority is this device's own until this says otherwise; only the person's own session changes it (the node refuses any other, at once,
    and records the change on the board), so this is the person's session of the board, which a process that cannot read the person's secret
    does not get.
    """
    return dict(person.on(s.client, s.board).call("device_trust", device=device, trusted=trusted))


def _stamped(entry: dict[str, Any], who: str) -> dict[str, Any]:
    """The standing the node stamped on a review by ``who``, or an empty dict when it carries none."""
    found = entry.get("standing")
    return found if isinstance(found, dict) and found.get("name") == who and isinstance(found.get("model"), str) else {}


def _ended_for_cause(s: Session) -> dict[str, str]:
    """The sessions of this board retired as revoked or forged, by name, with why."""
    return {a.name: a.retired_reason for a in s.agents(retired=True) if a.retired and a.retired_reason in CAUSES}


def _live(s: Session, found: dict[str, Any]) -> dict[str, str]:
    """The verdict of each reviewer in ``found`` who was not retired as revoked or forged."""
    cause = _ended_for_cause(s)
    live = {}
    for found_review in found["reviews"]:
        who = found_review["by"]
        seen = _stamped(found_review, who)
        if seen and who not in cause:
            live[who] = found_review["verdict"]
    return live


def rejected(s: Session, found: dict[str, Any]) -> bool:
    """Whether a reviewer in ``found`` (from `accepts`) stands with a reject.

    The node stamped each reviewer's name and model on its review, so a reviewer that ended normally still counts;
    one retired as ``revoked`` or ``forged`` after it reviewed no longer does.
    """
    return "reject" in _live(s, found).values()


def standing(s: Session, found: dict[str, Any]) -> str:
    """Why the reviews in ``found`` (from `accepts`) are not a standing accept, or an empty string. A reject stands whatever else is known;
    an accept counts only when the node could tell the commit's authors (`attributed`): a board with a git project on this device needs a
    local branch that carries the commit, and says so when none does (git failed, or the branch was deleted)."""
    live = _live(s, found).values()
    if "reject" in live:
        return "an independent reviewer rejected it"
    if found.get("attributed") is False:
        return ("needs review: no local branch of the project carries this commit, so its authors cannot be told and no accept counts; "
                "create or keep a local branch at it")
    return "" if "accept" in live else "needs review: no independent accept that still stands"
