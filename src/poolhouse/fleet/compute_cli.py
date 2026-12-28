"""``poolhouse serve plan --users N --context C``: which model each device of this node's pool serves.

The devices are the ones the Rust node lists (`roster.members`); nothing here knows who may join.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from typing import Any

from poolhouse.log import say, warn
from poolhouse.serve.fit import records
from poolhouse.serve.profile import profiles

from . import roster
from .applying import apply_plan, serving_table
from .plan import place, table as plan_table

__all__ = ["cmd_plan", "devices", "table"]

NODE_DOWN = ("The pool is the node's: start it, then join with 'poolhouse pool join --host HOST' "
             "or found one with 'poolhouse pool found NAME'.")


def table(rows: Sequence[dict[str, Any]]) -> str:
    """The devices, as text."""
    if not rows:
        return ("no device answered.\n"
                "  - is the daemon running there?  poolhouse\n"
                "  - is it a member?  poolhouse pool members")
    lines = [f"{'NAME':<16} {'URL':<28} {'ROOM':<16} {'STATE':<12} {'COMMIT':<9} SERVING"]
    for r in rows:
        state = "busy" if r["busy"] or r["free"] == 0 else "idle"
        if r.get("queued"):
            state += f" +{r['queued']}"
        if r.get("lock"):
            state = "measuring"
        if r.get("paused"):
            state = "paused"
        commit = str(r.get("commit") or "?").split()[0][:7] or "?"
        lines.append(f"{r['name']:<16} {r['base_url']:<28} {r['room']:<16} {state:<12} "
                     f"{commit:<9} {', '.join(r['serving']) or '-'}")
    return "\n".join(lines)


def devices(args: argparse.Namespace) -> list[dict[str, Any]] | None:
    """The answering devices, or None after saying that the node does not answer."""
    try:
        return roster.members(timeout_s=args.timeout, port=args.port)
    except PermissionError as exc:
        warn(f"{exc} {NODE_DOWN}")
        return None


def _measurements() -> tuple[list[Any], list[Any]]:
    """Every record of what scored best and every memory record this machine knows."""
    return profiles(), records()


def cmd_plan(args: argparse.Namespace) -> int:
    rows = devices(args)
    if rows is None:
        return 1
    servings, fits = _measurements()
    placement = place(args.users, args.context, rows, servings, fits, prefer=args.prefer)
    applied: list[dict[str, Any]] = []
    if args.apply and placement.rows:
        applied = apply_plan(placement, rows, root=args.root,
                             say=(lambda line: None) if args.json else print)
    if args.json:
        say(json.dumps({**placement.as_dict(), "applied": applied}, indent=1))
    else:
        if not rows:
            say(table(rows))
        say(plan_table(placement))
        if applied:
            say()
            say(serving_table(applied))
    return 0 if placement.rows and not placement.unplaced else 1
