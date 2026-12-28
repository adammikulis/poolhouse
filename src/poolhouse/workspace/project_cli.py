"""`poolhouse project` (also `poolhouse-workspace project`): the projects this computer holds, the removal of one, and sharing one's board with
another computer of the pool.

A launch registers the project it works in by itself (docs/design-isolated-launcher.md, 8.3); `remove` forgets one at once, so its folder is free
for another project, and is a session's (a lead's or a helper's) or a terminal's, as a launch is. `share`, `unshare` and `join` run in the
project's folder (`poolhouse.board.sharing`, docs/node.md, "Sharing a board with a device"). Nothing is asked and nothing waits.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from poolhouse import caller
from poolhouse.board import client as board_client, place, sharing
from poolhouse.command import Group, flag
from poolhouse.isolation import ancestry, projects, remove_project
from poolhouse.isolation.refusals import IsolationRefused
from poolhouse.log import say, warn
from poolhouse.workspace import board_cli
from poolhouse.workspace.cli_options import NODE_COMMON

__all__ = ["COMMAND", "GROUP", "OPTIONS", "main"]

VERBS = ("list", "remove", "share", "unshare", "join")
HELP = ("list the projects of this computer or remove one; share this project's board with another computer of the pool (share, unshare), "
        "or put this checkout on the board another computer offers for it (join)")
OPTIONS = [
    flag("verb", choices=VERBS, help=HELP),
    flag("target", nargs="?", default="", help="for remove: the project's id, or a folder of it (one that no longer exists too); "
                                               "for share and unshare: the other computer, by the name its pool lists it under"),
    flag("--from", dest="source", default="", metavar="DEVICE", help="for join: take the offer of this computer"),
]


def _held() -> list[dict[str, object]]:
    return [dict(row) for row in board_client.Client(ancestry.node_state()).call("project_list")]


def command(args: argparse.Namespace) -> int:
    """The `project` command."""
    if args.verb in ("share", "unshare", "join"):
        return _sharing(args)
    if args.verb == "list":
        rows = _held()
        say(json.dumps(rows) if args.json else "\n".join(f"{row['id']}  {', '.join(str(each['path']) for each in row['sources'])}" for row in rows)
            or "no projects")
        return 0
    if not args.target:
        raise ValueError("name the project to remove: its id, or a folder of it")
    try:
        board = remove_project(args.target)
    except IsolationRefused as why:
        warn(f"workspace: {why}")
        return 3
    say(json.dumps({"removed": board}) if args.json else f"removed {board}")
    return 0


def _sharing(args: argparse.Namespace) -> int:
    """`share`, `unshare` and `join`, for the project of the working directory."""
    client = board_client.Client(ancestry.node_state())

    def session(board: str):
        return sharing.acting(client, board, token_file=args.token_file, agent=args.agent)

    if args.verb == "join":
        def drop(folder: str) -> str:
            return projects.remove(folder, issuer=caller.who())

        try:
            done = sharing.join(client, Path.cwd(), source=args.source, session=session, drop=drop)
        except IsolationRefused as why:
            warn(f"workspace: {why}")
            return 3
        said = f"This folder is on the board {done.board}, shared with {done.device}; the two computers sync it from now on."
        if done.left:
            said += (f"\nIt was on the board {done.left} ({done.left_entries} entries of work), which stays on this computer, unmerged, "
                     f"and is read with --board {done.left}.")
        say(json.dumps({"board": done.board, "device": done.device, "left": done.left, "left_entries": done.left_entries}) if args.json else said)
        return 0
    if not args.target:
        raise ValueError(f"name the computer to {args.verb} this project with")
    shared = args.verb == "share"
    find = place.resolve if shared else place.existing
    board = find(client, Path.cwd(), args.board)
    device = sharing.share(session(board), args.target, shared=shared)["name"]
    if args.json:
        say(json.dumps({"board": board, "device": device, "shared": shared}))
    elif shared:
        say(f"This computer shares the board {board} with {device}. In its checkout of the project, run there: poolhouse project join\n"
            "Every computer of the pool can see the name of this project's folder and its board id.")
    else:
        say(f"This computer sends {device} nothing more of the board {board}. What was already copied there stays there.")
    return 0


COMMAND = board_cli.guarded(command)
GROUP = Group("poolhouse project", HELP, options=[*NODE_COMMON, *OPTIONS], run=COMMAND)
"""`poolhouse project`, the same command as `poolhouse-workspace project`."""
main = GROUP.run
