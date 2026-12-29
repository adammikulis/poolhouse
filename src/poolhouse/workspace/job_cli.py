"""The task commands of `poolhouse-workspace`: the board's tasks, their leases, outcomes and credit, on the node."""

from __future__ import annotations

import argparse
import json
from typing import Any

from poolhouse import isolation
from poolhouse.board.jobs import Jobs
from poolhouse.board.session import Session
from poolhouse.command import flag
from poolhouse.workspace import (
    backlog,
    job_integration,
    job_outcomes,
    job_source_recovery,
    limits,
    render,
    testruns,
    worktree_cleanup,
    worktree_lifecycle,
)
from poolhouse.workspace.cli_options import FOR_AGENT

__all__ = ["TABLE"]


def _payload(args: argparse.Namespace) -> Any:
    return json.loads(render.body(args.payload))


def _submit(args: argparse.Namespace, s: Session) -> Any:
    spec = _payload(args)
    if isinstance(spec, dict) and spec.get('origin') == 'own':
        isolation.require_attended('queuing a job that runs unboxed')
    return Jobs(s).submit(spec)


def _worktrees(args: argparse.Namespace, s: Session) -> Any:
    base = limits.root()
    if args.archive_obsolete:
        if args.cleanup or not args.bundle:
            raise ValueError('obsolete trial disposition requires only --archive-obsolete and --bundle')
        return worktree_lifecycle.archive_obsolete(base, s.name, args.archive_obsolete, args.bundle,
            lambda path: next((c.owner for c in s.claims("worktree") if c.key == path), ""))
    if args.bundle:
        raise ValueError('--bundle requires --archive-obsolete')
    if args.cleanup:
        return worktree_cleanup.cleanup(s, base, args.cleanup)
    return worktree_lifecycle.pending(base, s.name)


TABLE = (
    ("job-submit", "create a task of this board (JSON or - for stdin)", [flag("payload")],
     _submit),
    ("jobs", "the board's jobs and progress metrics", [FOR_AGENT], lambda a, s: Jobs(s).list()),
    ("job", "job lease, checkpoints, proposal and independent review", [flag("id")], lambda a, s: Jobs(s).get(a.id)),
    ("job-subscribe", "receive inbox status changes for a task", [flag("id")], lambda a, s: Jobs(s).subscribe(a.id)),
    ("job-unsubscribe", "stop inbox status changes for a task", [flag("id")], lambda a, s: Jobs(s).unsubscribe(a.id)),
    ("job-assign", "give a worker the task on a model; the worker claims the allocation printed while it holds a slot of that model",
     [flag("id"), flag("worker"), flag("model", help="the model id the worker's slot names"),
      flag("--capability", dest="capabilities", action="append", default=[], metavar="NAME",
           help="a capability the allocation provides (repeat for each)")],
     lambda a, s: Jobs(s).assign(a.id, a.worker, a.model, a.capabilities)),
    ("job-claim", "claim a queued task on an allocation made to you", [flag("id"), flag("allocation_id")],
     lambda a, s: Jobs(s).claim(a.id, a.allocation_id)),
    ("job-heartbeat", "renew your working task's lease", [flag("id")], lambda a, s: Jobs(s).heartbeat(a.id)),
    ("job-checkpoint", "save your working task's checkpoint (JSON or - for stdin)", [flag("id"), flag("payload")],
     lambda a, s: testruns.checkpoint(Jobs(s), a.id, _payload(a))),
    ("job-finish", "submit immutable artifact hashes for review (JSON or -)", [flag("id"), flag("payload")],
     lambda a, s: testruns.submit(Jobs(s), a.id, _payload(a))),
    ("job-review", "independently review a task (JSON or -)", [flag("id"), flag("payload")],
     lambda a, s: job_outcomes.session_review(s, a.id, _payload(a))),
    ("job-credit", "retry recording the credit of an independently reviewed outcome", [flag("id")],
     lambda a, s: job_outcomes.session_credit(s, a.id)),
    ("issue-subscribe", "receive inbox status changes for a repository issue", [flag("ref", metavar="OWNER/REPO#NUMBER")],
     lambda a, s: backlog.subscribe_issue(s, limits.root(), a.ref)),
    ("issue-unsubscribe", "stop inbox status changes for a repository issue", [flag("ref", metavar="OWNER/REPO#NUMBER")],
     lambda a, s: backlog.subscribe_issue(s, limits.root(), a.ref, False)),
    ("job-integrate", "gate an accepted native task and open its pull request; once merged, clean up", [flag("id")],
     lambda a, s: job_integration.integrate(s, limits.root(), a.id)),
    *job_source_recovery.TABLE,
    ("worktrees", "inspect or clean your landed coding checkout scopes",
     [flag("--cleanup", default="", help="remove an owned landed checkout and record its cleanup proof"),
      flag("--archive-obsolete", default="", help="record a removed obsolete automatic trial"),
      flag("--bundle", default="", help="complete preserved Git bundle for the obsolete trial")], _worktrees),
)
