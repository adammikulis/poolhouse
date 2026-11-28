"""poolhouse-runtime: ensure, status and rollback for the installed runtime."""

from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

from poolhouse import (
    authority,
    build_update,
    caller,
    jobs,
    node_launch,
    node_pool,
    runtime,
    runtime_age,
    runtime_await,
    runtime_board,
    runtime_checkout_env,
    runtime_coalesce,
    runtime_deploy,
    runtime_git,
    runtime_host,
    runtime_inputs,
    runtime_launchers,
    runtime_source,
    runtime_stale,
    runtime_store,
    runtime_trust,
    runtime_unmerged,
    session_identity,
    worktreerules,
)
from poolhouse.command import Group, flag
from poolhouse.coordination import cli as coordination_cli
from poolhouse.fleet import runtime_wheel
from poolhouse.fleet.launch import HTTP_PORT
from poolhouse.fleet.runtime_paths import default_root
from poolhouse.home import expand
from poolhouse.lock import Busy, held_by, only_one
from poolhouse.log import say, warn
from poolhouse.serve import broker_wire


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


def _lead(primary: Path) -> str:
    """The name of the authenticated lead agent running this command, or "" when the node has no session for it: a published commit needs
    no identity (the delegated gate of a foreground deploy and an unmerged commit's approval each ask for the session themselves). An
    authenticated helper starts no deploy."""
    if session_identity.is_live_child(cwd=primary):
        raise runtime_deploy.DeployError("a subagent starts no runtime deploy")
    try:
        return runtime_unmerged.current_actor(primary).name
    except runtime_deploy.DeployError:
        return ""


def plan_from(args: argparse.Namespace, *, deploying: bool = True) -> runtime_deploy.Plan:
    """The deploy plan an ensure, status or rollback command names, built from the recorded primary checkout."""
    if deploying and caller.marked() and session_identity.is_live_child(cwd=_checkout(args.checkout)):
        raise runtime_deploy.DeployError("a subagent starts no runtime deploy")
    primary = runtime_trust.primary_for(_checkout(args.checkout), deploying=deploying,
                                        delegated=getattr(args, "via", "") == authority.DELEGATED)
    exception = getattr(args, "allow_unmerged", False)
    commit = runtime_deploy.resolve_commit(primary, getattr(args, "ref", "HEAD"))
    if deploying and caller.marked():
        requested, args.agent = args.agent, _lead(primary)
        previous = getattr(args, "_reviewed_approval", None)
        if isinstance(previous, runtime_unmerged.Approval) and previous.actor != args.agent:
            raise runtime_deploy.DeployError("the runtime approval belongs to another agent")
        if requested and requested != args.agent:
            raise runtime_deploy.DeployError("runtime deployment needs the caller's own identity")
    if exception and caller.marked():
        exception = getattr(args, "_reviewed_approval", None) or runtime_unmerged.approve(primary, commit, args.review_branch)
    if deploying:
        runtime_deploy.admit(primary, commit, allow_unmerged=exception)
    if isinstance(exception, runtime_unmerged.Approval):
        args.ref, args.review_branch, args._reviewed_approval = commit, exception.branch, exception
    baseline = json.loads(args.automatic_from) if getattr(args, "automatic_from", "") else None
    if baseline is not None and (not isinstance(baseline, list) or len(baseline) not in (0, 5)
                                 or any(not isinstance(value, str) for value in baseline)):
        raise runtime_deploy.DeployError("invalid automatic runtime selection snapshot")
    return runtime_deploy.Plan(primary, commit, _launchers(args.launchers),
                               runtime_trust.floor(primary), args.timeout, args.wait, args.agent,
                               allow_unmerged=exception, automatic_from=tuple(baseline) if baseline is not None else None,
                               boundary_wait_s=getattr(args, "boundary_wait", 0.0))


def _start_background(argv: list[str]) -> None:
    root = runtime_deploy.prepare_root()
    log = root / "ensure.log"
    runtime_coalesce.rotate(log)
    os.close(os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
    kept = {name: os.environ.pop(name) for name in runtime_trust.IDENTITY if name in os.environ}
    try:
        jobs.detach("poolhouse.runtime_cli", argv, log=log)
    finally:
        os.environ.update(kept)


def _building() -> str:
    for name in ("deploy.lock", SETTLE):
        lock = runtime.directory() / name
        if lock.exists() and (holder := held_by(lock)):
            return holder
    return ""


SETTLE = "settle.lock"


def _again(args: argparse.Namespace) -> list[str]:
    """The ensure command line that repeats this one without --background, for a process that carries no agent identity (`_start_background`)."""
    words = ["ensure", "--ref", args.ref, "--timeout", str(args.timeout), "--wait", str(args.wait),
             "--automatic-from", json.dumps(runtime_deploy.automatic_selection())]
    for name in ("checkout", "launchers"):
        if getattr(args, name):
            words += [f"--{name}", getattr(args, name)]
    return words + [f"--{name.replace('_', '-')}" for name in ("force", "force_build") if getattr(args, name)] \
        + ([] if args.now else ["--settle"])


def _audited(args: argparse.Namespace, command: str, plan: runtime_deploy.Plan, result: str, detail: str = "") -> None:
    verb = f"{command} --force-build" if getattr(args, "force_build", False) else command
    runtime_trust.audit(verb, plan.commit, result, agent=args.agent, detail=detail,
                        via=getattr(args, "via", ""), source=str(plan.checkout))


def _ensure(args: argparse.Namespace) -> int:
    if getattr(args, "hook_refresh", False) and session_identity.is_live_child(
            cwd=_checkout(args.checkout), asserted_name=args.agent):
        return 0
    if args.settle and not args.now and not getattr(args, "automatic_from", ""):
        args.automatic_from = json.dumps(runtime_deploy.automatic_selection())
    if args.background:
        runtime_trust.refresh()
    else:
        args.via = runtime_trust.authorize("ensure", cwd=_checkout(args.checkout))
    try:
        return _updated(args)
    finally:   # after the update, so a command run from the copy this replaces has already imported what it needs
        _repair_checkout_environments()


def _repair_checkout_environments() -> None:
    """Replace each copy of Poolhouse in the recorded checkout's own environments (`runtime_checkout_env`). Each repair, made or
    not, is one line; one that fails does not change the command's result."""
    primary = runtime_trust.recorded_primary()
    if primary is None or (caller.marked() and session_identity.is_live_child(cwd=primary)):
        return
    for done in runtime_checkout_env.repair(primary):
        (say if done.ok else warn)(f"poolhouse runtime: {done.line}")


def _updated(args: argparse.Namespace) -> int:
    """The runtime half of an admitted ensure: bring the selection to the checkout's commit, here or in a detached process."""
    if args.allow_unmerged and args.background:
        raise runtime_deploy.DeployError("--allow-unmerged builds in the foreground")
    if not args.background and not args.no_update and not args.allow_unmerged and not getattr(args, "automatic_from", ""):
        _caught_up(args)
    plan = _planned(args)
    if plan is None:
        return 0
    if args.background:
        settled = runtime_deploy.settled(plan)
        if (not settled and getattr(args, "hook_refresh", False) and not args.force and not args.force_build
                and (same := _documentation_refresh(plan)) is not None):
            detail = f"automatic documentation-only refresh omitted; built from {same.commit[:7]}"
            say(f"source {plan.commit[:7]}: {detail}")
            _audited(args, "ensure --background", plan, "documentation-refresh-omitted", detail)
            return 0
        if settled:
            say(f"runtime {plan.commit[:7]} is {settled}")
        elif _building():
            settled = "building"
            say("runtime build already running")
        else:
            settled = "started"
            _start_background(_again(args))
            say(f"runtime {plan.commit[:7]} is building in the background; log: {runtime.directory() / 'ensure.log'}")
        _audited(args, "ensure --background", plan, settled)
        return 0
    if args.settle and not args.now:
        return _settled(args)
    return 0 if _run(args, plan).ok else 1


def _documentation_refresh(plan: runtime_deploy.Plan) -> runtime.Runtime | None:
    """A healthy unchanged selection eligible for documentation-only automatic refresh omission."""
    chosen = runtime_deploy.healthy(plan)
    if chosen is None or chosen.commit == plan.commit:
        return None
    before = runtime_deploy.automatic_selection()
    expected = (str(chosen.prefix), chosen.commit, chosen.version, chosen.identity, str(runtime_store.epoch_of(chosen.prefix)))
    if (before != expected or (plan.automatic_from is not None and plan.automatic_from != before)
            or not runtime_inputs.documentation_only(plan.checkout, chosen.commit, plan.commit)):
        return None
    if (runtime_deploy.resolve_commit(plan.checkout) != plan.commit
            or runtime_deploy.automatic_selection() != before
            or runtime_deploy.healthy(plan) != chosen):
        return None
    return chosen


def _planned(args: argparse.Namespace) -> runtime_deploy.Plan | None:
    """The plan for the checkout's tip; none when the tip is not on the remote yet and a waiter for its push builds it."""
    try:
        return plan_from(args)
    except runtime_source.Unpublished as exc:
        if args.background:
            if getattr(args, "hook_refresh", False) and not args.force and not args.force_build:
                prospective = plan_from(args, deploying=False)
                if (prospective.checkout == exc.checkout and prospective.commit == exc.commit
                        and (same := _documentation_refresh(prospective)) is not None):
                    detail = ("unpublished source; no deployment: automatic documentation-only refresh omitted; "
                              f"built from {same.commit[:7]}")
                    say(f"source {prospective.commit[:7]}: {detail}")
                    _audited(args, "ensure --background", prospective, "unpublished-documentation-refresh-omitted", detail)
                    return None
            _awaiting(args, exc)
            return None
        if not args.await_published:
            raise
    return _awaited(args)


def _awaited(args: argparse.Namespace) -> runtime_deploy.Plan:
    """The plan for the tip once origin holds it, following the branch while it moves; the authority is checked again after the wait."""
    try:
        plan = runtime_await.following(lambda: plan_from(args), args.await_published)
    except Busy:
        raise runtime_deploy.DeployError("not built: another runtime build is already waiting for a push") from None
    args.via = runtime_trust.authorize("ensure", cwd=plan.checkout)
    return plan


def _awaiting(args: argparse.Namespace, why: Exception) -> None:
    """A background refresh for a commit the remote does not hold yet: one detached process waits for the push, then builds."""
    if runtime_await.waiting():
        say("runtime build already waiting for a push")
    else:
        _start_background([*_again(args), "--await-published", str(runtime_await.AWAIT_S)])
        say(f"{why}; a background build starts when the push arrives; log: {runtime.directory() / 'ensure.log'}")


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
    runtime_trust.authorize(args.cmd)
    build_update.pin(on)
    runtime_trust.audit(args.cmd, "", "pinned" if on else "unpinned", agent=args.agent)
    say("this device's build is pinned: it will not update itself" if on else "this device follows its pool's newest build again")
    return 0


def _run(args: argparse.Namespace, plan: runtime_deploy.Plan) -> runtime_deploy.Outcome:
    previous = str(runtime_store.selection().get("commit", ""))
    outcome = runtime_deploy.ensure(plan, force=args.force, force_build=args.force_build,
                                    after_wait=lambda: runtime_trust.authorize("ensure", cwd=plan.checkout))
    if outcome.action in ("switched", "recovered"):
        allowed = (plan.allow_unmerged if isinstance(plan.allow_unmerged, runtime_unmerged.Approval) else plan.commit) \
            if plan.allow_unmerged and outcome.commit == plan.commit else ""
        outcome = _with_node(outcome, allowed, plan.boundary_wait_s)
        outcome = _with_broker(outcome)
    _audited(args, "ensure", plan, outcome.action, outcome.detail)
    runtime_board.announce(outcome, previous, runtime_deploy.acting(plan), verb="ensure")
    say(f"{outcome.action} {outcome.commit[:7]} {outcome.detail}".strip())
    return outcome


def _with_node(outcome: runtime_deploy.Outcome, allow_unmerged_commit: str | runtime_unmerged.Approval = "",
               boundary_wait_s: float = 0.0) -> runtime_deploy.Outcome:
    """Move the running node onto the new runtime's binary and say what happened; the board is on disk, so nothing is lost."""
    moved = node_launch.swap(allow_unmerged_commit=allow_unmerged_commit, boundary_wait_s=boundary_wait_s)
    detail = "; ".join(part for part in (outcome.detail, f"node {moved['action']}: {moved['detail']}") if part)
    return runtime_deploy.Outcome("failed" if moved["action"] == "failed" else outcome.action, outcome.commit, detail)


def _with_broker(outcome: runtime_deploy.Outcome) -> runtime_deploy.Outcome:
    """Have the machine's broker, which still runs the code it started with, hand over to one on the new runtime. Its servers and
    their holders are taken in by the next one, which the next call starts; a broker with work it cannot hand over goes by itself
    when that work ends."""
    try:
        said = {"gone": "broker replaced: the next call starts one on this runtime",
                "busy": "broker runs older code and has work it cannot hand over yet; it is replaced when that work ends"
                }.get(broker_wire.replace_stale(), "")
    except (OSError, ValueError, broker_wire.BrokerError) as exc:
        said = f"broker not asked to hand over: {exc}"
    return runtime_deploy.Outcome(outcome.action, outcome.commit, "; ".join(part for part in (outcome.detail, said) if part))


def _settled(args: argparse.Namespace) -> int:
    """Wait until the tip has stopped moving, build only that tip, and build again only if it moved meanwhile."""
    try:
        with only_one(runtime_deploy.prepare_root() / SETTLE, wait=False, note="ensure waiting"):
            return 0 if runtime_coalesce.coalesced(lambda: plan_from(args), lambda plan: _run(args, plan)).ok else 1
    except Busy as exc:
        say(f"runtime build already waiting or running: {exc}")
        return 0


def _rollback(args: argparse.Namespace) -> int:
    args.via = runtime_trust.authorize("rollback", cwd=_checkout(args.checkout))
    previous = str(runtime_store.selection().get("commit", ""))
    plan = plan_from(args)
    outcome = runtime_deploy.rollback(plan, args.to)
    _audited(args, "rollback", plan, outcome.action, outcome.detail)
    runtime_board.announce(outcome, previous, runtime_deploy.acting(plan), verb="rollback to")
    say(f"{outcome.action} {outcome.commit[:7]} {outcome.detail}".strip())
    return 0 if outcome.ok else 1


def _restart_host(args: argparse.Namespace) -> int:
    args.via = runtime_trust.authorize("restart-host")
    outcome = runtime_host.restart(args.port, expand(args.root) if args.root else default_root(),
                                   wait_s=args.within, force=args.force)
    runtime_trust.audit("restart-host", outcome.commit, outcome.action, agent=args.agent, detail=outcome.detail, via=args.via)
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
            warn(f"poolhouse runtime: ignoring {name}: an agent marker is set, so the state root is the account's own")
        try:
            return run(args)
        except (runtime_deploy.DeployError, OSError, ValueError) as exc:
            warn(f"poolhouse runtime: {exc}")
            if args.cmd != "status":
                runtime_trust.audit(args.cmd, getattr(args, "ref", ""), "refused", agent=args.agent, detail=str(exc))
            return 1
    return wrapped


def _verdict(plan: runtime_deploy.Plan) -> str:
    settled = runtime_deploy.settled(plan)
    if settled == "held":
        return f"held, ensure will not build {plan.commit[:7]} until the branch moves"
    if not settled and (same := _documentation_refresh(plan)) is not None:
        return f"automatic documentation-only refresh would be omitted; built from {same.commit[:7]}"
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
        when = time.strftime("%F %T", time.localtime(runtime_age.verified_at(candidate.prefix)))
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
        lines += runtime_stale.stale_lines(Path(row["prefix"]), runtime_age.verified_at(Path(row["prefix"])))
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
    return [p.pid for p in runtime_stale.older_than(runtime_stale.running(), prefix, runtime_age.verified_at(prefix))]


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
            "kept": [{"commit": c.commit, "prefix": str(c.prefix), "verified_at": runtime_age.verified_at(c.prefix)}
                     for c in runtime_store.candidates()],
            "state": runtime_store.read_state(), "node": node_launch.status(), "building": _building(),
            "older_processes": _older_pids(row),
            "unmanaged": runtime_store.unmanaged()}


COMMON = [
    flag("--checkout", default="", help="source checkout (default: the one recorded)"),
    flag("--launchers", default="", help="console launcher directory (default: Poolhouse state bin)"),
    flag("--timeout", type=float, default=runtime_deploy.BUILD_TIMEOUT),
    flag("--wait", type=float, default=runtime_deploy.CLAIM_WAIT_S, help="seconds to wait for another owner's install claim"),
    flag("--agent", default="", help="workspace agent that holds the claims and posts the outcome (default: the environment's)"),
]

GROUP = Group("poolhouse runtime", "Build, verify and select the installed runtime from the source checkout; status; rollback.")
GROUP.add("ensure", _reported(_ensure), help="make the checkout's commit the selected runtime", options=[
    *COMMON, flag("--ref", default="HEAD"),
    flag("--hook-refresh", action="store_true", help=argparse.SUPPRESS),
    flag("--automatic-from", default="", help=argparse.SUPPRESS),
    flag("--boundary-wait", type=float, default=runtime_git.BOUNDARY_WAIT_S,
         help="seconds to wait for another cutover to finish; the refusal names who holds the boundary"),
    flag("--await-published", type=float, default=0.0, help=argparse.SUPPRESS),
    flag("--force", action="store_true", help="rebuild even when held or current"),
    flag("--allow-unmerged", action="store_true", help="deploy the exact source commit using its standing independent approval"),
    flag("--review-branch", default="", help="the reviewed branch (default: find a standing review of the exact commit)"),
    flag("--force-build", action="store_true", help="build again at once after a failed build (needs an agent)"),
    flag("--now", action="store_true", help="skip the stability delay before a background build"),
    flag("--settle", action="store_true", help="wait until the tip has been unchanged for a few minutes, then build only the newest tip"),
    flag("--background", action="store_true", help="return at once; build in a detached process"),
    flag("--no-update", action="store_true", help="do not first bring a device that is behind its pool onto the pool's build")])
GROUP.add("update", _reported(_update), help="bring this device onto the newest build its pool runs, when it is behind and nothing is in the way",
          options=[flag("--agent", default=""), flag("--json", action="store_true")])
for _word, _about in (("pin", "keep this device on its current build: it stops updating itself and is shown as pinned"),
                      ("unpin", "let this device follow its pool's newest build again")):
    GROUP.add(_word, _reported(_pin), help=_about, options=[flag("--agent", default="")])
GROUP.add("status", _reported(_status), help="show the selected runtime, the fallbacks kept and unmanaged trees",
          options=[*COMMON, flag("--json", action="store_true")])
GROUP.add("rollback", _reported(_rollback), help="select the newest earlier verified runtime (needs an agent)",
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
