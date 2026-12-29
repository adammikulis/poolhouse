"""The `approval` command of `poolhouse-workspace`: ask for grants, and have the decision at once.

`request` is decided by policy before it returns (`poolhouse.board.autoapprove`): this device's key signs what the caller may have, and the rest is
refused with the reason, before any request exists. Only an action the person chose to approve on their phone comes back pending; `status ID`
reads what became of it.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from poolhouse.board import autoapprove
from poolhouse.board.approval import Approval, Ask
from poolhouse.command import flag
from poolhouse.log import say
from poolhouse.workspace import board_cli

__all__ = ["COMMAND", "OPTIONS"]

VERBS = ("request", "status")
OPTIONS = [
    flag("verb", choices=VERBS, help="request ACTION[:RESOURCE]..., or status ID"),
    flag("items", nargs="*", help="the asks: ACTION or ACTION:RESOURCE; for status, the request's id"),
    flag("--for", dest="lasts", default="1h", metavar="TIME", help="how long each grant lasts once approved: 90m, 12h, 30d (default 1h)"),
    flag("--uses", type=int, default=0, help="how often each may be used (default: as often as it is needed)"),
    flag("--review", action="store_true", help="each use needs an independent review behind it"),
    flag("--note", default="", help="your own words for the request, up to 160 plain characters (shown as yours, checked by nobody)"),
    flag("--job", default="", metavar="REF", help="the job on the board the request came from"),
    flag("--expect-policy", default="", choices=("", "open", "secure"), help="what you believe the pool's join policy is; the node refuses the request if it is not"),
]


def _asks(args: argparse.Namespace) -> list[Ask]:
    if not args.items:
        raise ValueError("name what to ask for: ACTION or ACTION:RESOURCE, for example add_device or link_write:demo>lab")
    return [Ask(action, resource or "*", args.lasts, args.uses or None, args.review) for action, _, resource in (i.partition(":") for i in args.items)]


def _shown(a: Approval) -> dict[str, Any]:
    return {"id": a.id, "state": a.state, "message": a.message(), "risk": a.risk, "grants": list(a.grants), "text": a.text}


def command(args: argparse.Namespace) -> int:
    """The `approval` command: 0 once approved, 3 while pending or when refused."""
    session = board_cli.connect(args)
    if args.verb == "status":
        if len(args.items) != 1:
            raise ValueError("name one request: approval status ID")
        made = Approval.of(session.call("approval_status", id=args.items[0]))
    else:
        made = autoapprove.request(session, _asks(args), note=args.note, job=args.job, expect_policy=args.expect_policy)
    if args.json:
        say(json.dumps(_shown(made)))
    else:
        say(f"{made.id}  {made.state}: {made.message()}\n\nwhat the request says:\n{made.text}")
    return 0 if made.state == "approved" else 3


COMMAND = board_cli.guarded(command)
