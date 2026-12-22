"""``poolhouse-serve memory|limits|reclaim``: how much of this machine poolhouse may take,
and stopping the servers nobody is using."""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import limits as limits_record
from poolhouse.command import Refused, flag
from poolhouse.log import say, warn
from poolhouse.ownership import lease_file, recorded_servers
from poolhouse.serve import fit, reclaim as reclaiming, wired_cli
from poolhouse.serve.kvcache import DEFAULT_KV_CACHE
from poolhouse.serve.process import machine_memory
from poolhouse.units import human_bytes, parse_duration

__all__ = ["OPTIONS_LIMITS", "OPTIONS_MEMORY", "OPTIONS_RECLAIM", "Limits", "Machine", "adopt_unmanaged", "cmd_limits",
           "cmd_memory", "cmd_reclaim", "limits", "memory", "reclaim", "reclaim_once"]

@dataclass(frozen=True, slots=True)
class Machine:
    """What a model may use here, what is installed, and what is held right now."""

    room: int
    total: int
    held: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class Limits:
    """What this machine allows, where that is written, and what a model may use."""

    lines: tuple[str, ...]
    where: Path
    machine: int
    room: int


def memory() -> Machine:
    """What a model may use here, what is installed, and what is held right now."""
    from poolhouse.hub import room, total_memory

    now = room()
    return Machine(now, total_memory(), machine_memory() if now else None)


def adopt_unmanaged(mode: str) -> None:
    """Set whether the broker adopts llama-servers it did not start: off or auto."""
    limits_record.changed(adopt_unmanaged=mode)


def limits(*, memory_size: str = "", servers: int | None = None, slots: int | None = None,
           idle: str = "", clear: bool = False) -> Limits:
    """Set whatever is named, then read back what this machine allows.

    Every limit is off until somebody sets one. Raises `Refused` on a size or a length of
    time that cannot be read.
    """
    from poolhouse.hub import machine_room

    if clear:
        return Limits((), limits_record.clear(), 0, 0)

    asked: dict[str, Any] = {}
    if memory_size:
        try:
            asked["memory_bytes"] = fit.parse_room(memory_size)
        except ValueError as why:
            raise Refused(str(why)) from why
    if idle:
        seconds = parse_duration(idle)
        if seconds is None:
            raise Refused(f"cannot read {idle!r} as a length of time; try 10m")
        asked["idle_s"] = seconds
    for name, value in (("servers", servers), ("slots", slots)):
        if value is not None:
            asked[name] = int(value)
    if asked:
        limits_record.changed(**asked)

    read_back = limits_record.read()
    machine = machine_room()
    return Limits(tuple(read_back.said()), limits_record.where(), machine,
                  read_back.room(machine))


def reclaim(*, idle: str = "") -> tuple[float, Any]:
    """The idle seconds to reclaim after, and a fresh watcher to look with.

    Raises `Refused` when no idle time is given and none is set.
    """

    older = parse_duration(idle) if idle else limits_record.read().idle_s
    if not older:
        raise Refused("no idle time given and none is set; nothing to reclaim "
                      "(poolhouse-serve limits --idle 10m)")
    return older, reclaiming.Idleness()


def reclaim_once(older: float, watcher: Any, *, settle: float = 0.0,
                 say: Callable[[str], None] = print) -> Any:
    """One pass: look at what is recorded, wait ``settle`` seconds, stop what is idle."""
    watcher.look(dict(recorded_servers(lease_file())))
    if settle:
        time.sleep(settle)
    return reclaiming.reclaim_idle(older_than=older, idleness=watcher, say=say)


OPTIONS_MEMORY = [
    flag("--for", dest="for_model", default="", metavar="MODEL",
         help="size the wiring limit for this model (id, name or path)"),
    flag("--ctx", type=int, default=0, metavar="N",
         help="with --for: context length in tokens (default: the model's whole trained window)"),
    flag("--kv", default=DEFAULT_KV_CACHE, choices=["q8_0", "f16", "q4_0"],
         help="with --for: KV cache type (default: %(default)s)"),
    flag("--mtp", action=argparse.BooleanOptionalAction, default=True,
         help="with --for: serve with the MTP head, sharing the model's weights (default: on)"),
    flag("--cache-ram", type=int, default=8192, metavar="MB",
         help="with --for: the server's prompt cache cap in host RAM (default: %(default)s)"),
    flag("--limit", type=int, default=0, metavar="MB",
         help="preview: what the rest of the machine would have under this wiring "
              "limit, against what it holds now"),
]


def cmd_memory(args: argparse.Namespace) -> int:
    """``poolhouse-serve memory`` -- what this machine will let a model use, and for how long.

    On unified memory the ceiling that matters is `iogpu.wired_limit_mb`: a runtime setting
    that goes back to the default on every reboot.
    """
    if args.for_model:
        return wired_cli.run(args)
    machine = memory()
    total, now = machine.total, machine.room
    if not now:
        say("this machine does not report a wiring limit; nothing to do here")
        return 0

    say(f"a model may use about {human_bytes(now)}"
        + (f" of {human_bytes(total)} installed" if total else ""))
    if total:
        default = int(total * 0.75)
        if now > default * 1.02:
            say(f"  raised from the ~{human_bytes(default)} default -- and **not** kept: this "
                f"resets on reboot")
        else:
            say(f"  this is the default share; {human_bytes(total)} is installed")

    held = machine.held
    if held:
        say(f"\nright now: {human_bytes(held['used'])} used of {human_bytes(held['total'])} "
            f"({human_bytes(held['wired'])} wired, {human_bytes(held['free'])} free)")
        servers = held["servers"]
        others = held["others"]
        say(f"  llama-server(s): {human_bytes(servers)}; everything else: {human_bytes(others)}"
            + (f" -- {', '.join(held['largest'])}" if held["largest"] else ""))
        headroom = int(total) - int(now) if total else 0
        if total:
            say(f"  the limit leaves {human_bytes(headroom)} for everything else; the rest of "
                f"the machine holds {human_bytes(others)} now"
                + (" -- room to raise it" if others < headroom * 0.6
                   else " -- close to it; raising it means swapping when a model fills it"))
        want_mb = int(getattr(args, "limit", 0) or 0)
        if want_mb and total:
            left = int(total) - want_mb * 1024 * 1024
            say(f"  at {want_mb} MB the rest of the machine would have {human_bytes(left)}"
                + (" -- less than it holds now" if left < others else ""))
    say("\n  poolhouse-serve memory --for MODEL   to size it for a model")
    return 0


OPTIONS_LIMITS = [
    flag("--memory", default="", metavar="SIZE",
         help="the most a model and its caches may use here -- 90G, 24576M, a plain "
              "number of bytes. Every preflight, fit and lease reads it"),
    flag("--servers", type=int, default=None, metavar="N",
         help="the most model servers to run at once"),
    flag("--slots", type=int, default=None, metavar="N",
         help="the most conversations one server may hold"),
    flag("--idle", default="", metavar="TIME",
         help="stop a server unused for this long -- 10m, 1h, 600. "
              "`poolhouse-serve reclaim` and the fleet daemon act on it"),
    flag("--adopt-unmanaged", default="", metavar="MODE", choices=["", "off", "auto"],
         help="off (default): report llama-servers poolhouse did not start and leave them; "
              "auto: adopt one that passes the loopback, owner, binary and fingerprint "
              "checks and refuse the rest at once with the reason. POOLHOUSE_ADOPT_UNMANAGED "
              "overrides it"),
    flag("--clear", action="store_true", help="take every limit off this machine"),
]


def cmd_limits(args: argparse.Namespace) -> int:
    """``poolhouse-serve limits`` -- how much of this machine poolhouse may take.

    Set nothing and it prints what is set; every limit is off until somebody sets one.
    """
    try:
        if args.adopt_unmanaged:
            adopt_unmanaged(args.adopt_unmanaged)
        now = limits(memory_size=args.memory, servers=args.servers,
                     slots=args.slots, idle=args.idle, clear=bool(args.clear))
    except Refused as no:
        warn(f"error: {no.lines[0]}")
        return 2

    if args.clear:
        say(f"every limit is off; {now.where} says so")
        return 0

    if now.lines:
        say(f"what poolhouse may take here ({now.where}):")
        for line in now.lines:
            say(f"  {line}")
    else:
        say("nothing is limited here; poolhouse may use whatever this machine allows")
    if now.machine:
        say(f"\nthis machine allows {human_bytes(now.machine)}; a model may use "
            f"{human_bytes(now.room)}")
    return 0


OPTIONS_RECLAIM = [
    flag("--idle", default="", metavar="TIME",
         help="how long unused is idle (default: what `limits --idle` set)"),
    flag("--settle", default="30", metavar="TIME",
         help="how long to watch before deciding, on top of what earlier looks found "
              "(default: %(default)ss)"),
    flag("--watch", action="store_true",
         help="keep looking rather than making one pass"),
    flag("--every", default="60", metavar="TIME",
         help="with --watch: how often to look (default: %(default)ss)"),
]


def cmd_reclaim(args: argparse.Namespace) -> int:
    """``poolhouse-serve reclaim`` -- stop the servers nobody is using.

    Idleness is asked of each server and what the looks found is kept, so a pass adds
    `--settle` seconds of its own watching to whatever the daemon has already seen.
    """
    try:
        older, watcher = reclaim(idle=args.idle)
    except Refused as no:
        warn(no.lines[0])
        return 2
    if args.watch:
        every = parse_duration(args.every) or 60.0
        say(f"watching every {every:.0f}s, reclaiming after {older:.0f}s idle; "
            "Ctrl-C to stop", flush=True)
        try:
            with reclaiming.watching(older_than=older, every=every, idleness=watcher, hooks=reclaiming.WatchHooks(say=print)):
                while True:
                    time.sleep(3600)
        except KeyboardInterrupt:
            return 0
    stopped = reclaim_once(older, watcher, settle=parse_duration(args.settle) or 0.0)
    if not stopped:
        say("nothing has been idle that long")
    return 0
