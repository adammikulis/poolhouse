"""poolhouse-runtime: ensure, status and rollback for the installed runtime.

This module is the boundary of the deploy. It attributes each command to its caller and writes the activity record, tells
the board on a best-effort basis, moves the node onto a new runtime and builds the review an unmerged deploy needs. The
deploy itself (`runtime_deploy`) is local and takes no part in any of it: no command here is refused for lack of a person,
a lead agent or a session.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from poolhouse import (
    authority,
    build_update,
    jobs,
    node_launch,
    node_pool,
    person,
    runtime,
    runtime_board,
    runtime_coalesce,
    runtime_deploy,
    runtime_git,
    runtime_host,
    runtime_launchers,
    runtime_source,
    runtime_stale,
    runtime_store,
    runtime_trust,
    runtime_unmerged,
    worktreerules,
)
from poolhouse.command import Group, flag
from poolhouse.coordination import cli as coordination_cli
from poolhouse.fleet import runtime_wheel
from poolhouse.fleet.launch import HTTP_PORT
from poolhouse.fleet.runtime_paths import default_root
from poolhouse.home import expand
from poolhouse.lock import held_by
from poolhouse.log import say, warn
from poolhouse.sentinel import human

PIN_GATE = "runtime.deploy"


def _source(path: Path) -> Path:
    if not (path / "src" / "poolhouse" / "__init__.py").is_file():
        raise runtime_deploy.DeployError(f"{path} is not a poolhouse source checkout")
    return path


def _checkout(named: str) -> Path:
    if named:
        return _source(expand(named).resolve())
    for candidate in (runtime_store.read_state().get("checkout"), runtime_wheel.source_checkout()):
        if candidate:
            return _source(expand(str(candidate)).resolve())
    raise runtime_deploy.DeployError("no source checkout recorded: pass --checkout")


def _launchers(named: str) -> Path:
    return expand(named).absolute() if named else runtime_launchers.directory()


def _agent(args: argparse.Namespace) -> str:
    """The workspace agent a command is attributed to: `--agent`, else the environment's, else none."""
    return args.agent or os.environ.get(authority.AGENT_ENV, "")


def plan_from(args: argparse.Namespace, *, deploying: bool = True) -> runtime_deploy.Plan:
    """The deploy plan an ensure, status or rollback command names, built from the recorded primary checkout."""
    primary = runtime_trust.primary_for(_checkout(args.checkout), deploying=deploying)
    exception = getattr(args, "allow_unmerged", False)
    if exception and person.marked() and (not runtime_unmerged.COMMIT.fullmatch(args.ref)
                                         or (args.agent and args.agent != os.environ.get(authority.AGENT_ENV))):
        raise runtime_deploy.DeployError("reviewed runtime deployment needs the full commit SHA and the caller's own identity")
    commit = runtime_deploy.resolve_commit(primary, getattr(args, "ref", "HEAD"))
    if exception and person.marked():
        exception = runtime_unmerged.approve(primary, commit, args.review_branch)
    if deploying:
        runtime_deploy.admit(primary, commit, allow_unmerged=exception)
    baseline = json.loads(args.automatic_from) if getattr(args, "automatic_from", "") else None
    if baseline is not None and (not isinstance(baseline, list) or len(baseline) not in (0, 5)
                                 or any(not isinstance(value, str) for value in baseline)):
        raise runtime_deploy.DeployError("invalid automatic runtime selection snapshot")
    return runtime_deploy.Plan(primary, commit, _launchers(args.launchers), runtime_trust.floor(primary), args.timeout, _agent(args),
                               allow_unmerged=exception, automatic_from=tuple(baseline) if baseline is not None else None,
                               boundary_wait_s=getattr(args, "boundary_wait", 0.0))


def _start_background(argv: list[str]) -> None:
    root = runtime_deploy.prepare_root()
    log = root / "ensure.log"
    runtime_coalesce.rotate(log)
    os.close(os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
    jobs.detach("poolhouse.runtime_cli", argv, log=log)


def _building() -> str:
    lock = runtime.directory() / "deploy.lock"
    return held_by(lock) if lock.exists() else ""


def _again(args: argparse.Namespace) -> list[str]:
    """The ensure command line that repeats this one without --background, as a refresh that follows the tip."""
    words = ["ensure", "--ref", args.ref, "--timeout", str(args.timeout),
             "--automatic-from", json.dumps(runtime_deploy.automatic_selection())]
    for name in ("checkout", "launchers", "agent"):
        if getattr(args, name):
            words += [f"--{name}", getattr(args, name)]
    return words + (["--force"] if args.force else [])


def _audited(args: argparse.Namespace, command: str, commit: str, result: str, detail: str = "") -> None:
    runtime_trust.audit(command, commit, result, agent=_agent(args), detail=detail)


def _ensure(args: argparse.Namespace) -> int:
    if args.allow_unmerged:
        if args.background:
            raise runtime_deploy.DeployError("--allow-unmerged builds in the foreground")
        if not person.marked():
            human.mint("deploy an unmerged commit", args.ref)
    if not args.background and not args.no_update and not args.allow_unmerged and not args.automatic_from:
        _caught_up(args)
    plan = _planned(args)
    if plan is None:
        return 0
    if args.background:
        settled = runtime_deploy.settled(plan)
        if settled:
            say(f"runtime {plan.commit[:7]} is {settled}")
        elif _building():
            settled = "building"
            say("runtime build already running")
        else:
            settled = "started"
            _start_background(_again(args))
            say(f"runtime {plan.commit[:7]} is building in the background; log: {runtime.directory() / 'ensure.log'}")
        _audited(args, "ensure --background", plan.commit, settled)
        return 0
    if args.automatic_from:
        return 0 if runtime_coalesce.following(plan, lambda: _retarget(args), lambda planned: _run(args, planned)).ok else 1
    return 0 if _run(args, dataclasses.replace(plan, queue_s=args.timeout)).ok else 1


def _planned(args: argparse.Namespace) -> runtime_deploy.Plan | None:
    """The plan for the checkout's tip; none, for a background refresh, when origin does not hold the tip yet: the push that publishes it starts the build."""
    try:
        return plan_from(args)
    except runtime_source.Unpublished as exc:
        if not args.background:
            raise
        say(f"{exc}; the refresh that follows its push builds it")
        return None


def _retarget(args: argparse.Namespace) -> runtime_deploy.Plan | None:
    """The plan for the tip as it is now, against the selection as it is now; none when origin does not hold the tip."""
    args.automatic_from = json.dumps(runtime_deploy.automatic_selection())
    try:
        return plan_from(args)
    except runtime_source.Unpublished:
        return None


def _caught_up(args: argparse.Namespace) -> None:
    """Bring a device that is behind its pool onto the pool's build before anything else (`poolhouse.build_update`)."""
    result = build_update.update_once(agent=args.agent)
    if result.action not in ("current", "no-node", "off"):
        say(f"build {result.action}: {result.detail}")


def _update(args: argparse.Namespace) -> int:
    result = build_update.update_once(agent=args.agent)
    say(f"build {result.action}: {result.detail}".strip() if not args.json else json.dumps({"action": result.action, "detail": result.detail, "target": result.target}))
    return 1 if result.action == "failed" else 0


def _pin(args: argparse.Namespace) -> int:
    on = args.cmd == "pin"
    if person.marked():
        authority.require(PIN_GATE, f"runtime {args.cmd}")
    build_update.pin(on)
    _audited(args, args.cmd, "", "pinned" if on else "unpinned")
    say("this device's build is pinned: it will not update itself" if on else "this device follows its pool's newest build again")
    return 0


def _run(args: argparse.Namespace, plan: runtime_deploy.Plan) -> runtime_deploy.Outcome:
    previous = str(runtime_store.selection().get("commit", ""))
    outcome = runtime_deploy.ensure(plan, force=args.force)
    if outcome.action in ("switched", "recovered"):
        allowed = (plan.allow_unmerged if isinstance(plan.allow_unmerged, runtime_unmerged.Approval) else plan.commit) \
            if plan.allow_unmerged and outcome.commit == plan.commit else ""
        outcome = _with_node(outcome, allowed, plan.boundary_wait_s)
    _audited(args, "ensure", plan.commit, outcome.action, outcome.detail)
    runtime_board.announce(outcome, previous, runtime_board.acting(plan.checkout, _agent(args)), verb="ensure")
    say(f"{outcome.action} {outcome.commit[:7]} {outcome.detail}".strip())
    return outcome


def _with_node(outcome: runtime_deploy.Outcome, allow_unmerged_commit: str | runtime_unmerged.Approval = "",
               boundary_wait_s: float = 0.0) -> runtime_deploy.Outcome:
    """Move the running node onto the new runtime's binary and say what happened; the board is on disk, so nothing is lost."""
    moved = node_launch.swap(allow_unmerged_commit=allow_unmerged_commit, boundary_wait_s=boundary_wait_s)
    detail = "; ".join(part for part in (outcome.detail, f"node {moved['action']}: {moved['detail']}") if part)
    return runtime_deploy.Outcome("failed" if moved["action"] == "failed" else outcome.action, outcome.commit, detail)


def _rollback(args: argparse.Namespace) -> int:
    previous = str(runtime_store.selection().get("commit", ""))
    plan = plan_from(args)
    outcome = runtime_deploy.rollback(plan, args.to)
    _audited(args, "rollback", plan.commit, outcome.action, outcome.detail)
    runtime_board.announce(outcome, previous, runtime_board.acting(plan.checkout, _agent(args)), verb="rollback to")
    say(f"{outcome.action} {outcome.commit[:7]} {outcome.detail}".strip())
    return 0 if outcome.ok else 1


def _restart_host(args: argparse.Namespace) -> int:
    outcome = runtime_host.restart(args.port, expand(args.root) if args.root else default_root(),
                                   wait_s=args.within, force=args.force)
    _audited(args, "restart-host", outcome.commit, outcome.action, outcome.detail)
    say(f"{outcome.action} {outcome.commit[:7]} {outcome.detail}".strip())
    return 0 if outcome.ok else 1


def _status(args: argparse.Namespace) -> int:
    plan = plan_from(args, deploying=False)
    say(json.dumps(status_record(plan), indent=2) if args.json else "\n".join(status_lines(plan)))
    return 0


def _reported(run: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    def wrapped(args: argparse.Namespace) -> int:
        for name in os.environ.keys() - worktreerules._git_environment().keys():
            os.environ.pop(name, None)
        for name in runtime_trust.ignore_redirects():
            warn(f"poolhouse runtime: ignoring {name}: this process was started by an agent")
        try:
            return run(args)
        except (runtime_deploy.DeployError, OSError, ValueError) as exc:
            warn(f"poolhouse runtime: {exc}")
            if args.cmd != "status":
                _audited(args, args.cmd, getattr(args, "ref", ""), "refused", str(exc))
            return 1
    return wrapped


def _verdict(plan: runtime_deploy.Plan) -> str:
    settled = runtime_deploy.settled(plan)
    if settled == "held":
        return f"held, ensure will not build {plan.commit[:7]} until the branch moves"
    return "yes" if settled else f"no, ensure would build {plan.commit[:7]}"


def status_lines(plan: runtime_deploy.Plan) -> list[str]:
    """The installed runtime, the commit it should be, the fallbacks kept and the last outcome."""
    root = runtime.directory()
    row, record = runtime_store.selection(root), runtime_store.read_state(root)
    chosen = runtime_deploy.healthy(plan)
    lines = [f"runtimes     {root}",
             f"source       {plan.checkout} at {plan.commit[:7]}" + (f" (epoch floor {plan.floor})" if plan.floor else ""),
             f"selected     {str(row.get('commit', 'none'))[:7]} {'healthy' if chosen else 'NOT HEALTHY'}  {row.get('prefix', '')}",
             f"current      {_verdict(plan)}",
             f"launchers    {plan.launchers or 'none recorded'}"]
    for candidate in runtime_store.candidates(root):
        mark = "*" if str(candidate.prefix) == row.get("prefix") else " "
        when = time.strftime("%F %T", time.localtime(runtime_store.verified_at(candidate.prefix)))
        lines.append(f"  {mark} {candidate.commit[:7]}  verified {when}  {candidate.prefix}")
    if record.get("held"):
        lines.append(f"held         {record['held'].get('commit', '')[:7]}: {record['held'].get('reason', '')}")
    if record.get("last_failure"):
        failure = record["last_failure"]
        lines.append(f"last failure {failure.get('commit', '')[:7]}: {failure.get('detail', '')[-300:]}")
    lines.append(node_line())
    pool = node_pool.status()
    lines += [line for line in (node_pool.build_line(pool), build_update.last_line(), *node_pool.reach_lines(pool)) if line]
    if _building():
        lines.append(f"building     {_building()}")
    if row.get("prefix"):
        lines += runtime_stale.stale_lines(Path(row["prefix"]), runtime_store.verified_at(Path(row["prefix"])))
    foreign = runtime_store.unmanaged(root)
    for tree in foreign:
        lines.append(f"unmanaged    {tree['path']}  {tree['bytes']} bytes  {'process inside' if tree['in_use'] else 'idle'}")
    if foreign:
        lines.append(f"note         {len(foreign)} tree(s), {sum(t['bytes'] for t in foreign)} bytes, were not created by this tool: "
                     "it never removes them; you decide")
    return lines


def _older_pids(row: dict) -> list[int]:
    if not row.get("prefix"):
        return []
    prefix = Path(row["prefix"])
    return [p.pid for p in runtime_stale.older_than(runtime_stale.running(), prefix, runtime_store.verified_at(prefix))]


def node_line() -> str:
    """The node's line in `runtime status`: version, pid, socket, uptime and health, or that it is not answering."""
    node = node_launch.status()
    if not node["healthy"]:
        return f"node         NOT RUNNING  {node['socket']}" + ("  (supervisor waiting to restart it)" if node["supervised"] else "")
    up = f"{node['uptime_s']:.0f}s" if node["uptime_s"] is not None else "unknown"
    return (f"node         {node['version']}  pid {node['pid']}  up {up}  healthy ({node['latency_ms']} ms)  {node['socket']}"
            + ("  supervised" if node["supervised"] else "") + ("  PINNED to the previous binary" if node["pinned"] else ""))


def status_record(plan: runtime_deploy.Plan) -> dict:
    """The status as data: the selected commit, whether it is current and healthy, and the kept runtimes."""
    row = runtime_store.selection()
    return {"selected": row.get("commit", ""), "wanted": plan.commit, "current": runtime_deploy.current(plan), "settled": runtime_deploy.settled(plan),
            "healthy": runtime_deploy.healthy(plan) is not None, "floor": plan.floor,
            "kept": [{"commit": c.commit, "prefix": str(c.prefix), "verified_at": runtime_store.verified_at(c.prefix)}
                     for c in runtime_store.candidates()],
            "state": runtime_store.read_state(), "node": node_launch.status(), "building": _building(),
            "older_processes": _older_pids(row),
            "unmanaged": runtime_store.unmanaged()}


COMMON = [
    flag("--checkout", default="", help="source checkout (default: the one recorded)"),
    flag("--launchers", default="", help="console launcher directory (default: Poolhouse state bin)"),
    flag("--timeout", type=float, default=runtime_deploy.BUILD_TIMEOUT),
    flag("--agent", default="", help="workspace agent the command is attributed to and the outcome is posted as (default: the environment's)"),
]

GROUP = Group("poolhouse runtime", "Build, verify and select the installed runtime from the source checkout; status; rollback.")
GROUP.add("ensure", _reported(_ensure), help="make the checkout's commit the selected runtime", options=[
    *COMMON, flag("--ref", default="HEAD"),
    flag("--automatic-from", default="", help=argparse.SUPPRESS),
    flag("--boundary-wait", type=float, default=runtime_git.BOUNDARY_WAIT_S,
         help="seconds to wait for another cutover to finish; the refusal names who holds the boundary"),
    flag("--force", action="store_true", help="rebuild even when held or current"),
    flag("--allow-unmerged", action="store_true", help="deploy an exact independently reviewed source commit while delegated, or confirm at a terminal"),
    flag("--review-branch", default="", help="the branch whose exact commit an independent review accepted, for a delegated source deployment"),
    flag("--background", action="store_true", help="return at once; build in a detached process that follows the tip"),
    flag("--no-update", action="store_true", help="do not first bring a device that is behind its pool onto the pool's build")])
GROUP.add("update", _reported(_update), help="bring this device onto the newest build its pool runs, when it is behind and nothing is in the way",
          options=[flag("--agent", default=""), flag("--json", action="store_true")])
for _word, _about in (("pin", "keep this device on its current build: it stops updating itself and is shown as pinned"),
                      ("unpin", "let this device follow its pool's newest build again")):
    GROUP.add(_word, _reported(_pin), help=_about, options=[flag("--agent", default="")])
GROUP.add("status", _reported(_status), help="show the selected runtime, the fallbacks kept and unmanaged trees",
          options=[*COMMON, flag("--json", action="store_true")])
GROUP.add("rollback", _reported(_rollback), help="select the newest earlier verified runtime",
          options=[*COMMON, flag("--to", default="", help="commit prefix to select")])

GROUP.add("restart-host", _reported(_restart_host), help="restart the running host (the app's daemon) onto the selected runtime, keeping its port and root",
          options=[flag("--port", type=int, default=HTTP_PORT), flag("--root", default="", help="the host's state root (default: the app's)"),
                   flag("--within", type=float, default=runtime_host.RESTART_WAIT_S, help="seconds to wait for the host to report the selected commit; 0 returns at once"),
                   flag("--force", action="store_true", help="restart even when the host already runs the selected commit"),
                   flag("--agent", default="", help="workspace agent the restart is attributed to (default: the environment's)"),
                   flag("--label", default="", help="helper label shown beside the agent")])

GROUP.add("coordination", coordination_cli.handle, help="prepare or verify an optional local metadata API",
          options=coordination_cli.options)

main = GROUP.run


if __name__ == "__main__":
    raise SystemExit(main())
