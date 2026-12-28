"""Availability and working hours for one selected pool device, or a pause of all of them."""
from __future__ import annotations

import argparse
import json

from poolhouse.command import Group, flag, option
from poolhouse.fleet import compute_cli, roster
from poolhouse.fleet.pausing import Answer, Fanout, minutes_of, pause_fleet, pause_table, until
from poolhouse.fleet.remote import DiscoveryError, Member
from poolhouse.fleet.runtime_paths import default_root
from poolhouse.http import ServerError
from poolhouse.log import say, warn


def _member(args: argparse.Namespace) -> Member:
    if args.name:
        return Member.find_one(name=args.name)
    token = roster.owner_token()
    if not token:
        raise OSError("there is no owner token of this device's own daemon to present: a sandboxed process is kept from it, and a daemon "
                      "that never started has made none (`poolhouse` starts it)")
    return Member(f"http://127.0.0.1:{args.port}", token)


def _every(args: argparse.Namespace, *, resume: bool, minutes: float | None = None, span: str = "") -> int:
    """Pause or resume every device of the pool that answers, naming each one that did not."""
    rows = compute_cli.devices(args)
    if rows is None:
        return 1
    answers = pause_fleet(Fanout(args.root or default_root(), resume=resume, minutes=minutes,
                                 reason="" if resume else args.reason), rows)
    say(json.dumps([a.public() for a in answers], indent=1) if args.json
        else pause_table(answers, resume=resume, span=span))
    return 0 if answers and all(a.ok for a in answers) else 1


def _one(args: argparse.Namespace, out: dict, *lines: str) -> None:
    """Say what one device answered, as text or as the same record ``--all`` lists."""
    say(json.dumps([Answer(args.name or "this device", True, until(out), not args.name).public()], indent=1)
        if args.json else "\n".join(lines))


def _pause(args: argparse.Namespace) -> int:
    if args.all and args.name:
        warn("name one device or give --all, not both")
        return 2
    minutes = minutes_of(args.span)
    if args.span and minutes is None:
        warn(f"{args.span!r} is not a length of time; try '2h', '90m' or '45s'")
        return 2
    if args.all:
        return _every(args, resume=False, minutes=minutes, span=args.span)
    out = _member(args).availability("pause", minutes=minutes or 0, reason=args.reason)
    _one(args, out, out["unavailable_because"],
         f"  it will start taking work again on its own in {args.span}" if minutes
         else "  run 'poolhouse device resume' when you are done with it")
    return 0


def _resume(args: argparse.Namespace) -> int:
    if args.all and args.name:
        warn("name one device or give --all, not both")
        return 2
    if args.all:
        return _every(args, resume=True)
    out = _member(args).availability("resume")
    _one(args, out, until(out))
    return 0


def _schedule(args: argparse.Namespace) -> int:
    if ((args.action in ("busy", "free") and not args.when)
            or (args.action == "clear" and args.when)):
        warn("schedule busy/free requires hours; schedule clear takes no hours")
        return 2
    member = _member(args)
    if args.action == "clear":
        member.availability("clear_windows")
        say("cleared; it will take work at any hour")
        return 0
    if args.action:
        out = member.availability("window", spec=args.when, busy=args.action == "busy")
        say("schedule now:")
    else:
        out = member.availability()
        say("available now" if out["available"] else f"NOT available: {out['unavailable_because']}")
    for window in out.get("windows", []):
        say(f"  busy  {window}")
    if not args.action:
        if out.get("reserved"):
            held = out["reserved"]
            say(f"  held by {held['holder']} for another {held['seconds_left']:.0f}s")
        if not out.get("windows") and not out.get("reserved") and out["available"]:
            say("  no schedule set -- it will take work at any hour")
    return 0


TARGET = (flag("--name", default="", help="another device in this pool (default: this device)"),
          flag("--port", type=int, default=8770))
EVERY = (*TARGET,
         flag("--all", action="store_true", help="every device of the pool that answers, this one included"),
         flag("--root", default=None, help="--all: the daemon's state folder (default: the installed one)"),
         flag("--timeout", type=float, default=2.0, help="--all: seconds to wait for each device"),
         option("json"))
COMMAND = Group("poolhouse device", "Availability and working hours for one selected pool device, or a pause of all of them.",
                errors=(DiscoveryError, PermissionError, ServerError, OSError),
                epilog="First-time device preparation: poolhouse device setup --help")
COMMAND.add("pause", _pause, help="stop taking work; the device's configured stop/leave policy governs running jobs",
            options=[*EVERY, flag("--for", dest="span", default="", metavar="TIME", help="resume by itself after this long: 2h, 90m, 45s"),
                     flag("--reason", default="", help="shown to the pool")])
COMMAND.add("resume", _resume, help="start taking work again", options=EVERY)
COMMAND.add("schedule", _schedule, help="show working hours, mark busy/free hours, or clear them",
            options=[*TARGET, flag("action", nargs="?", choices=("busy", "free", "clear")),
                     flag("when", nargs="?", default="", help="hours, for example mon-fri 09:00-17:00")])


main = COMMAND.run
