"""Pool membership commands backed by this device's Rust node."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict, is_dataclass
from typing import Any

from poolhouse import errors, node_join
from poolhouse.api import pool
from poolhouse.fleet import roster
from poolhouse.fleet.onboard.cli import add_service_commands, run as run_service
from poolhouse.fleet.remote import NO_SERVICES, Member, MemberError
from poolhouse.log import say

JOIN_CODE_ENV = "POOLHOUSE_JOIN_CODE"


def parser() -> argparse.ArgumentParser:
    """Return the parser for pool membership operations."""
    root = argparse.ArgumentParser(prog="poolhouse pool", description=__doc__)
    commands = root.add_subparsers(dest="cmd", required=True)
    for name in ("status", "members", "found", "add-device", "join", "listen", "remove", "trust", "leave", "end-leases"):
        command = commands.add_parser(name)
        command.add_argument("--json", action="store_true", help="print the structured node result")
        if name == "found":
            command.add_argument("name", nargs="?", default=None, help="the pool's name (default: this computer's)")
            command.add_argument("--policy", choices=("open", "secure"), default="secure",
                                 help="secure: devices join with a code (default); open: devices on this network can join without one")
        elif name == "add-device":
            command.add_argument("--ttl", type=int, default=300, help="seconds the join code remains valid")
            command.add_argument("--role", choices=("guest", "owner"), default="guest",
                                 help="guest: model calls only (default); owner: one of your own devices, made by your own session")
        elif name == "join":
            command.add_argument("code", nargs="?", default="", help=f"the code the other device showed (else {JOIN_CODE_ENV} in the environment)")
            command.add_argument("--host", required=True, help="the device offering the pool: its address, host:port or a web address it shows")
            command.add_argument("--port", type=int, default=pool.DEFAULT_PORT)
            command.add_argument("--fingerprint", default="", help="the signed beacon's fingerprint for an open pool")
        elif name == "remove":
            command.add_argument("device")
        elif name == "trust":
            command.add_argument("device", help="a member's name or fingerprint")
            command.add_argument("--revoke", action="store_true", help="stop counting this device's jobs and grants")
        elif name == "members":
            command.add_argument("--include-removed", action="store_true")
        elif name == "end-leases":
            command.add_argument("device", nargs="?", default="", help="a member's name or fingerprint (default: every member)")
            command.add_argument("--port", type=int, default=roster.DEFAULT_HTTP_PORT, help="the port of this device's daemon")
    def common(command):
        command.add_argument("--json", action="store_true")
        command.add_argument("--state", default="")
        return command
    add_service_commands(commands, common)
    return root


def execute(args: argparse.Namespace) -> Any:
    """Run one operation through the node-backed pool API."""
    match args.cmd:
        case "status":
            return pool.status()
        case "members":
            return pool.members(include_removed=args.include_removed)
        case "found":
            return pool.found(args.name, args.policy)
        case "add-device":
            return pool.add_device(args.ttl, args.role)
        case "join":
            return pool.join(args.host, args.code or os.environ.get(JOIN_CODE_ENV, ""), port=args.port, fingerprint=args.fingerprint)
        case "listen":
            try:
                node_join.consent(node_join.DEFAULT_PORT, node_join.DEFAULT_BEACON_PORT)
            except node_join.PoolError as exc:
                raise errors.Error(str(exc)) from exc
            return pool.listen(agreed=True)
        case "remove":
            return pool.remove(args.device)
        case "trust":
            return pool.trust(args.device, not args.revoke)
        case "leave":
            return pool.leave()
        case "end-leases":
            return {"ended": _end_leases(args.port, args.device)}
        case _:
            raise errors.Error("Unknown pool operation.")


def _end_leases(port: int, device: str) -> list[dict]:
    """End the leases members hold on this device's models, through its own daemon."""
    token = roster.owner_token()
    if not token:
        raise errors.Error("there is no owner token of this device's daemon to present: a sandboxed process is kept from it, and a "
                           "daemon that never started has made none (`poolhouse` starts it)")
    try:
        return Member(f"http://127.0.0.1:{port}", token).end_member_leases(device)
    except (MemberError, OSError, ValueError) as why:
        raise errors.Error(f"this device's daemon did not end them: {why}") from why


def _serving() -> list[dict[str, Any]]:
    """Which device of the pool serves what now: each one whose compute service answers, its served models as ``model:port``.
    A session here uses another device's with ``--on DEVICE``."""
    try:
        rows = roster.members()
    except NO_SERVICES:
        return []   # no compute service answers for this device, which `status` itself does not need
    return [{"device": row["name"], "self": row["is_self"], "models": row["serving"]} for row in rows]


def _structured(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, (list, tuple)):
        return [_structured(one) for one in value]
    return value


def main(argv: list[str] | None = None) -> int:
    """Run the public pool command and preserve the node's operation state."""
    args = parser().parse_args(argv)
    try:
        if args.cmd in ("bootstrap", "share", "fetch", "signing"):
            return run_service(args)
        result = _structured(execute(args))
        if args.cmd == "status":
            result = {**result, "serving": _serving()}
    except errors.Error as exc:
        result = {"error": str(exc)}
        if isinstance(exc, pool.Refusal):
            result.update(needs=exc.needs, where=exc.where, then=exc.then)
        say(json.dumps(result) if args.json else str(exc))
        return 1
    say(result["say"] if args.cmd == "found" and not args.json else json.dumps(result, indent=None if args.json else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
