"""The jobs posted to one board as one session uses them: the node's `job_*` methods with their arguments checked first.

The node folds the job entries and decides who may take each step; this side checks the shape of what is sent (the
same bounds the node enforces) and answers times in seconds.
"""

from __future__ import annotations

from typing import Any

from poolhouse.board import jobspec
from poolhouse.board.session import Session

__all__ = ["Jobs"]

CHECKPOINT = {"summary", "progress", "commit", "environment"}


def _checkpoint(value: Any) -> dict[str, str]:
    if type(value) is not dict or set(value) - CHECKPOINT:
        raise ValueError("unsupported checkpoint fields")
    fields = {key: jobspec.text(item, key, 2000) for key, item in value.items()}
    if not fields.get("summary"):
        raise ValueError("a checkpoint summary is required")
    return fields


class Jobs:
    """Submit, claim, work, finish, review and land the jobs of the session's board."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def _call(self, method: str, **params: Any) -> Any:
        return jobspec.seconds(self.session.call(method, **params))

    def submit(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Post a job to the board, or return the one this session already made under the same source key.

        ``origin`` ``own`` says the words are the poster's own and hold no outside content, which only the person and a main session may
        say; a job without it, and one from another device, is run sandboxed."""
        return dict(self._call("job_submit", **jobspec.wire_spec(jobspec.job_spec(spec))))

    def list(self) -> dict[str, Any]:
        """Every job with its lease, checkpoints, proposal and reviews, and the board's overview and metrics."""
        return dict(self._call("job_list"))

    def get(self, ident: str) -> dict[str, Any]:
        """One job in full."""
        return dict(self._call("job_get", job=ident))

    def admit(self, ident: str) -> dict[str, Any]:
        """Read this worker's working job after checking its job and model leases."""
        if type(ident) is not str or ident.count(":") != 2 or not jobspec.JOB_ID.fullmatch(ident):
            raise ValueError("job admission requires the canonical job entry ID")
        return dict(self._call("job_admit", job=ident))

    def subscribe(self, ident: str, subscriber: str = "") -> dict[str, Any]:
        """Hear the job's state changes in the inbox; a parent may subscribe its worker."""
        return dict(self._call("job_watch", job=ident, on=True, **({"who": subscriber} if subscriber else {})))

    def unsubscribe(self, ident: str) -> dict[str, Any]:
        """Stop hearing them."""
        return dict(self._call("job_watch", job=ident, on=False))

    def watchers(self, ident: str) -> list[str]:
        """The sessions that follow the job."""
        return list(self.session.call("job_watchers", job=ident)["watchers"])

    def assign(self, ident: str, worker: str, model: str, capabilities: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
        """Give ``worker`` the job on ``model``; the allocation the worker claims while it holds a slot of that model."""
        return dict(self._call("job_assign", job=ident, worker=worker, model=model, capabilities=list(capabilities)))

    def claim(self, ident: str, allocation_id: str) -> dict[str, Any]:
        """Take a queued job on an allocation made to this session; the job lease."""
        return dict(self._call("job_claim", job=ident, assign=allocation_id))

    def heartbeat(self, ident: str) -> dict[str, Any]:
        """Renew the lease of the job this session is working."""
        return dict(self._call("job_beat", job=ident))

    def checkpoint(self, ident: str, value: dict[str, Any]) -> dict[str, Any]:
        """Record progress under the live lease."""
        return dict(self._call("job_checkpoint", job=ident, **_checkpoint(value)))

    def finish(self, ident: str, value: dict[str, Any]) -> dict[str, Any]:
        """Hand in artifact hashes and claimed checks for independent review."""
        fields = jobspec.submission(value)
        return dict(self._call("job_finish", job=ident, **{**fields, "usage": jobspec.wire_usage(fields["usage"])}))

    def review(self, ident: str, decision: dict[str, Any]) -> dict[str, Any]:
        """Decide a submitted job as an independent session."""
        job = self.get(ident)
        proposal = job.get("proposal") or {}
        fields = jobspec.review_decision(decision, job["acceptance"], proposal.get("artifacts", {}))
        if "verified_usage" in fields:
            fields["verified_usage"] = jobspec.wire_usage(fields["verified_usage"])
        return dict(self._call("job_review", job=ident, **fields))

    def block(self, ident: str, reason: str, kind: str = "infrastructure") -> dict[str, Any]:
        """Record that the job cannot go on, without an outcome."""
        return dict(self._call("job_block", job=ident, reason=jobspec.text(reason, "blocked reason", 2000), kind=kind))

    def recover(self, ident: str, reason: str) -> dict[str, Any]:
        """Put a job whose lease expired back in the queue, spending one retry."""
        return dict(self._call("job_ready", job=ident, reason=jobspec.text(reason, "resume reason", 2000), expired=True))

    def resume(self, ident: str, reason: str) -> dict[str, Any]:
        """Put a blocked job back in the queue once what blocked it is dealt with."""
        return dict(self._call("job_ready", job=ident, reason=jobspec.text(reason, "resume reason", 2000), expired=False))

    def scope(self, ident: str, scope: dict[str, Any]) -> dict[str, Any]:
        """Record the checkout reserved for the job, whose landing then completes it."""
        return dict(self._call("job_scope", job=ident, scope=scope))

    def record(self, ident: str, kind: str, rid: str, record: dict[str, Any]) -> dict[str, Any]:
        """Keep an integration, an attempt or an event of landing the job; a later record of one id adds to it."""
        return dict(self._call("job_record", job=ident, kind=kind, rid=rid, record=record))

    def complete(self, ident: str, landed: str) -> dict[str, Any]:
        """Mark an accepted job completed by the commit that landed it."""
        return dict(self._call("job_complete", job=ident, landed=landed))
