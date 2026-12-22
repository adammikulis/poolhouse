"""``poolhouse serve profile``: the settings a model scored best with for each workload."""

from __future__ import annotations

import argparse
import json
from typing import Any

from poolhouse.command import Refused, flag, option
from poolhouse.log import say, warn
from poolhouse.serve import profile
from poolhouse.serve.profile import ASK, WORKLOADS, how_measured, said

__all__ = ["OPTIONS", "cmd_profile", "servings"]

OPTIONS = [
    flag("model", nargs="?", default="",
         help="a model file, path or hf: reference; every record with none"),
    flag("--for", dest="workload", default="", choices=sorted(WORKLOADS),
         metavar="WORKLOAD",
         help=f"one workload rather than all of them: "
              f"{'; '.join(f'{k}, {v}' for k, v in WORKLOADS.items())}"),
    option("json", help="the records as JSON, exactly as they are kept"),
]


def servings(model: str = "", *, workload: str = "") -> list[Any]:
    """Every record of what scored best: every record, one workload's, or one model's -- with no
    workload named, every record that model has of its own, in workload order.

    Raises `Refused` when a model is named and nothing has measured it.
    """
    every = profile.profiles()
    if workload:
        named = profile.workload_named(workload)
        if not model:
            return [one for one in every if one.workload == named]
        found = profile.profile_for(model, workload=named, records=every)
        if found is None:
            raise Refused(f"nothing measured for {model.rsplit('/', 1)[-1]} doing {named}, "
                          f"and nothing measured it for {profile.ASK} either."
                          + profile.how_measured())
        return [found]
    if not model:
        return every
    mine = []
    for named in profile.WORKLOADS:
        found = profile.profile_for(model, workload=named, records=every)
        if found is not None and found.workload == named:
            mine.append(found)
    if not mine:
        raise Refused(f"nothing measured for {model.rsplit('/', 1)[-1]}." + profile.how_measured())
    return mine


def cmd_profile(args: argparse.Namespace) -> int:
    """``poolhouse serve profile [MODEL] [--for WORKLOAD]`` -- the settings a model scored
    best in, one block per workload.

    Exit 1 when a model was named and nothing has measured it for any workload.
    """
    model = str(getattr(args, "model", "") or "")
    wanted = str(getattr(args, "workload", "") or "")
    try:
        chosen = servings(model, workload=wanted)
    except Refused as no:
        warn(no.lines[0])
        return 1
    if getattr(args, "json", False):
        say(json.dumps([one.as_dict() for one in chosen], indent=2))
        return 0
    if not chosen:
        say("nothing has been measured yet." + how_measured().replace(" measures it", " measures one", 1))
        return 0
    say("\n\n".join(said(one) for one in chosen))
    if model and not wanted:
        held = {one.workload for one in chosen}
        for named in (w for w in WORKLOADS if w not in held):
            say(f"\nnothing has measured {model.rsplit('/', 1)[-1]} for {named} "
                f"({WORKLOADS[named]}); `--for {named}` serves the {ASK} record and "
                f"says so")
    return 0
