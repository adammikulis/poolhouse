"""poolhouse-runtime: ensure, status and rollback for the installed runtime.

This module is the boundary of the deploy. It attributes each command to its caller and writes the activity record, tells
the board on a best-effort basis, moves the node onto a new runtime and builds the review an unmerged deploy needs. The
deploy itself (`runtime_deploy`) is local and takes no part in any of it. A published `ensure` and a `restart-host` are refused
for no lack of a person, a lead agent or a session. A process an agent started needs the node to authenticate its session (revived
from its native session id first) for a `rollback` and for `ensure --allow-unmerged`, and `pin` and `unpin` keep the
`runtime.deploy` gate; a process no agent started needs none of them.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import sys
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
    runtime_board,
    runtime_checkout_env,
    runtime_coalesce,
    runtime_deploy,
    runtime_git,
    runtime_host,
    runtime_inputs,
    runtime_launchers,
    runtime_retire,
    runtime_source,
    runtime_store,
    runtime_trust,
    runtime_unmerged,
    session_identity,
    strays,
    worktreerules,
)
from poolhouse.board import session as board_session
from poolhouse.board.client import Client, NodeError
from poolhouse.command import Group, flag
from poolhouse.coordination import cli as coordination_cli
from poolhouse.fleet import runtime_wheel
from poolhouse.fleet.launch import HTTP_PORT
from poolhouse.fleet.runtime_paths import default_root
from poolhouse.home import expand
from poolhouse.lock import held_by
from poolhouse.log import say, warn
from poolhouse.serve import broker_wire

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


def _lead(primary: Path) -> str:
    """The name of the authenticated lead agent running this command, or "" when the node has no session for it: a published commit needs
    no identity (an unmerged commit's approval asks for the session itself). An authenticated helper starts no deploy."""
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
    primary = args._primary = runtime_trust.primary_for(_checkout(args.checkout), deploying=deploying)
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
    return runtime_deploy.Plan(primary, commit, _launchers(args.launchers), runtime_trust.floor(primary), args.timeout, args.agent,
                               allow_unmerged=exception, automatic_from=tuple(baseline) if baseline is not None else None,
                               boundary_wait_s=getattr(args, "boundary_wait", 0.0))


def start_background(argv: list[str]) -> None:
    """Run a `runtime` command in a detached process with no agent identity, logged to ensure.log."""
    root = runtime_deploy.prepare_root()
    log = root / "ensure.log"
    runtime_coalesce.rotate(log)
    os.close(os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
    kept = {name: os.environ.pop(name) for name in IDENTITY if name in os.environ}
    try:
        jobs.detach("poolhouse.runtime_cli", argv, log=log)
    finally:
        os.environ.update(kept)


def _building() -> str:
    lock = runtime.directory() / "deploy.lock"
    return held_by(lock) if lock.exists() else ""


def _again(args: argparse.Namespace) -> list[str]:
    """The ensure command line that repeats this one without --background, as a refresh that follows the tip, for a process that
    carries no agent identity (`_start_background`)."""
    words = ["ensure", "--ref", args.ref, "--timeout", str(args.timeout),
             "--automatic-from", json.dumps(runtime_deploy.automatic_selection())]
    for name in ("checkout", "launchers"):
        if getattr(args, name):
            words += [f"--{name}", getattr(args, name)]
    return words + (["--force"] if args.force else [])


IDENTITY = (*caller.AGENT_MARKERS, authority.AGENT_ENV, authority.SUBAGENT_ENV, board_session.TOKEN_ENV, "POOLHOUSE_BOARD",
            "POOLHOUSE_SESSION_HARNESS", "CLAUDE_ENV_FILE")
"""The variables that name an agent to a process: a build started in the background carries none of them and is audited as `system:runtime`."""


def _agent_context(label: str = "") -> bool:
    """Whether an agent started this process or names itself: an agent marker, a workspace agent, token or subagent variable, or a name."""
    return bool(caller.marked() or label or any(os.environ.get(name) for name in (authority.AGENT_ENV, board_session.TOKEN_ENV, authority.SUBAGENT_ENV)))


def _audited(args: argparse.Namespace, command: str, commit: str, result: str, detail: str = "") -> None:
    """Record one deploy command. The caller is the live main agent the node authenticates for this process, never the name `--agent` supplies:
    an agent whose session cannot be authenticated is recorded as unavailable, and a command with no agent behind it needs no session at all."""
    who = "" if _agent_context(args.agent) else None
    if who is not None:
        with contextlib.suppress(OSError, ValueError):
            who = authority.current_agent(cwd=getattr(args, "_primary", None) or runtime_trust.recorded_primary()).name
    runtime_trust.audit(command, commit, result, agent=who, detail=detail)


def _node_on_selection() -> None:
    """Start the node again when it advertises another build than the selected runtime's, or its supervisor runs an older runtime's code: each
    keeps what it was started with, and a selection that needs no build would otherwise leave it so."""
    if node_launch.behind() or node_launch.supervisor_behind():
        moved = node_launch.swap()
        say(f"node {moved['action']}: {moved['detail']}")


def _ensure(args: argparse.Namespace) -> int:
    if getattr(args, "hook_refresh", False) and session_identity.is_live_child(
            cwd=_checkout(args.checkout), asserted_name=args.agent):
        return 0
    follow_up = bool(args.automatic_from)   # the build a background ensure started: that command answers for its caller
    code = _updated(args)   # a refusal raises, so nothing below runs after one
    if not follow_up:   # last, so a command run from the copy this replaces has already imported what it needs
        _repair_checkout_environments(args)
    return code


def _repair_checkout_environments(args: argparse.Namespace) -> None:
    """Replace each stale copy of Poolhouse in the checkout's own environments (`runtime_checkout_env`) while the checkout's
    HEAD is admitted as published and the `runtime.deploy` gate passes the caller. Each copy replaced or left is one line and
    one activity record; neither changes the command's result."""
    primary = getattr(args, "_primary", None) or runtime_trust.recorded_primary()
    found = runtime_checkout_env.stale(primary) if primary else []
    if not found:
        return
    commit = ""
    try:
        commit = runtime_deploy.resolve_commit(primary)
        runtime_deploy.admit(primary, commit)
        authority.require(PIN_GATE, "runtime ensure: replace the checkout's stale copy", scope=authority.Scope(cwd=primary))
    except (runtime_deploy.DeployError, PermissionError) as exc:
        where = ", ".join(str(each) for each in found)
        done = [runtime_checkout_env.Repair(False, f"the stale copy of Poolhouse in {where} was left: {exc}")]
    else:
        done = runtime_checkout_env.repair(primary, commit, found)
    for each in done:
        (say if each.ok else warn)(f"poolhouse runtime: {each.line}")
        _audited(args, "ensure", commit, "checkout-copy-replaced" if each.ok else "checkout-copy-left", each.line)


def _updated(args: argparse.Namespace) -> int:
    """The runtime half of an ensure: bring the selection to the checkout's commit, here or in a detached process."""
    if args.background and os.environ.get(authority.SUBAGENT_ENV):
        raise runtime_deploy.DeployError("a subagent starts no runtime build")
    if args.allow_unmerged and args.background:
        raise runtime_deploy.DeployError("--allow-unmerged builds in the foreground")
    if args.allow_unmerged:
        _revived(args)
    else:
        _node_on_selection()
    if not args.background and not args.no_update and not args.allow_unmerged and not getattr(args, "automatic_from", ""):
        _caught_up(args)
    plan = _planned(args)
    if plan is None or _left_as_built(args, plan):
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
            start_background(_again(args))
            say(f"runtime {plan.commit[:7]} is building in the background; log: {runtime.directory() / 'ensure.log'}")
        _audited(args, "ensure --background", plan.commit, settled)
        return 0
    if args.automatic_from:
        return 0 if runtime_coalesce.following(plan, lambda: _retarget(args), lambda planned: _run(args, planned)).ok else 1
    return 0 if _run(args, dataclasses.replace(plan, queue_s=args.timeout)).ok else 1


def _automatic(args: argparse.Namespace) -> bool:
    """Whether no person is typing this ensure: an agent, a timer, a script or a background refresh."""
    return bool(getattr(args, "background", False) or caller.marked() or not sys.stdin.isatty())


def _left_as_built(args: argparse.Namespace, plan: runtime_deploy.Plan) -> bool:
    """Whether this ensure builds nothing: only documentation or tests changed, or nobody at a terminal asked and no update is
    due (`build_update.deferred`). `--force`, a reviewed deploy, the updater's own build and a first or broken install build."""
    if args.force or args.allow_unmerged or args.automatic_from or getattr(args, "decided", False) or runtime_deploy.settled(plan):
        return False
    if (same := _documentation_refresh(plan)) is not None:
        result, detail = "documentation-refresh-omitted", f"automatic documentation-only refresh omitted; built from {same.commit[:7]}"
    elif (_automatic(args) and runtime_deploy.healthy(plan) is not None
          and (why := build_update.deferred(node_pool.status(), time.time()))):
        result, detail = "update-deferred", f"not built: {why}"
    else:
        return False
    say(f"source {plan.commit[:7]}: {detail}")
    _audited(args, "ensure --background" if args.background else "ensure", plan.commit, result, detail)
    return True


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
    """The plan for the checkout's tip; none, for a background refresh, when origin does not hold the tip yet: the push that publishes it starts the build."""
    try:
        return plan_from(args)
    except runtime_source.Unpublished as exc:
        if not args.background:
            raise
        if getattr(args, "hook_refresh", False) and not args.force:
            prospective = plan_from(args, deploying=False)
            if (prospective.checkout == exc.checkout and prospective.commit == exc.commit
                    and (same := _documentation_refresh(prospective)) is not None):
                detail = ("unpublished source; no deployment: automatic documentation-only refresh omitted; "
                          f"built from {same.commit[:7]}")
                say(f"source {prospective.commit[:7]}: {detail}")
                _audited(args, "ensure --background", prospective.commit, "unpublished-documentation-refresh-omitted", detail)
                return None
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
    result = build_update.update_once(agent=args.agent, now=not _automatic(args))
    if result.action not in ("current", "no-node", "off"):
        say(f"build {result.action}: {result.detail}")


def _update(args: argparse.Namespace) -> int:
    result = build_update.update_once(agent=args.agent, now=not caller.marked())
    say(f"build {result.action}: {result.detail}".strip() if not args.json else json.dumps({"action": result.action, "detail": result.detail, "target": result.target}))
    return 1 if result.action == "failed" else 0


def _own_session(cwd: Path | None) -> None:
    """A lead agent whose token is gone, or that the node no longer knows, is registered again from the native session id its harness set
    (`board.session.revive`) before its authority is read, so a pin never asks a person for a session the harness still runs. A session
    that cannot be (a subagent, one retired for cause) is left to `authority.require`, which says so."""
    try:
        board_session.connect(cwd=cwd, client=Client(node_launch.default_state(), autostart=False)).whoami()
    except (NodeError, OSError, ValueError):
        return


def _revived(args: argparse.Namespace) -> None:
    """Register again, from its native session id, the lead agent of this process whose token is gone or unknown to the node, before a
    command that asks the node who it is (a rollback, a reviewed deploy); a published `ensure` asks nobody and never reaches the board."""
    if _agent_context(args.agent):
        _own_session(runtime_trust.recorded_primary() or _checkout(args.checkout))


def _gated(command: str) -> str:
    """The `runtime.deploy` gate of a pin: "person" for a process no agent started, else what `authority.require` answers for the agent."""
    if not (caller.marked() or os.environ.get(authority.SUBAGENT_ENV)):
        return authority.PERSON
    primary = runtime_trust.recorded_primary()
    _own_session(primary)
    return authority.require(PIN_GATE, f"runtime {command}", scope=authority.Scope(cwd=primary))


def _pin(args: argparse.Namespace) -> int:
    on = args.cmd == "pin"
    _gated(args.cmd)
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
        outcome = _with_broker(outcome)
        outcome = _with_retired(outcome)
        outcome = _with_host(outcome)
    _audited(args, "ensure", plan.commit, outcome.action, outcome.detail)
    runtime_board.announce(outcome, previous, runtime_board.acting(plan.checkout, plan.agent), verb="ensure")
    say(f"{outcome.action} {outcome.commit[:7]} {outcome.detail}".strip())
    return outcome


def _with_node(outcome: runtime_deploy.Outcome, allow_unmerged_commit: str | runtime_unmerged.Approval = "",
               boundary_wait_s: float = 0.0) -> runtime_deploy.Outcome:
    """Move the running node onto the new runtime's binary and say what happened; the board is on disk, so nothing is lost."""
    moved = node_launch.swap(allow_unmerged_commit=allow_unmerged_commit, boundary_wait_s=boundary_wait_s)
    detail = "; ".join(part for part in (outcome.detail, f"node {moved['action']}: {moved['detail']}") if part)
    return runtime_deploy.Outcome("failed" if moved["action"] == "failed" else outcome.action, outcome.commit, detail)


def _with_host(outcome: runtime_deploy.Outcome) -> runtime_deploy.Outcome:
    """Say where the app's host stands against the new runtime. It follows the selection by itself when nothing is running
    (`fleet.updates.follow_runtime`), so there is nothing to ask of anyone; this only reports it."""
    return runtime_deploy.Outcome(outcome.action, outcome.commit, "; ".join(part for part in (outcome.detail, runtime_host.status(HTTP_PORT, default_root()).strip()) if part))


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


def _with_retired(outcome: runtime_deploy.Outcome) -> runtime_deploy.Outcome:
    """Retire what still runs on an older runtime (`runtime_retire`): a test's leftovers are stopped, unused runtimes are removed, the rest is named."""
    prefix = runtime.selection_prefix()
    try:
        said = runtime_retire.retire(prefix) if prefix is not None else []
    except (OSError, ValueError, RuntimeError) as exc:
        said = [f"older processes not retired: {exc}"]
    return runtime_deploy.Outcome(outcome.action, outcome.commit, "; ".join(part for part in (outcome.detail, *said) if part))


def _rollback(args: argparse.Namespace) -> int:
    previous = str(runtime_store.selection().get("commit", ""))
    _revived(args)
    plan = plan_from(args)
    # A rollback selects an older build, so a process an agent started proves who it is first; a first install never needs one.
    if _agent_context(plan.agent) and runtime_board.acting(plan.checkout, plan.agent) is None:
        raise runtime_deploy.DeployError("rollback requires an authenticated agent")
    outcome = runtime_deploy.rollback(plan, args.to)
    _audited(args, "rollback", plan.commit, outcome.action, outcome.detail)
    runtime_board.announce(outcome, previous, runtime_board.acting(plan.checkout, plan.agent), verb="rollback to")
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
            warn(f"poolhouse runtime: ignoring {name}: an agent marker is set, so the state root is the account's own")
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
    lines.append(runtime_host.status(HTTP_PORT, default_root()))
    pool = node_pool.status()
    lines += [line for line in (node_pool.build_line(pool), build_update.last_line(), *node_pool.reach_lines(pool)) if line]
    if _building():
        lines.append(f"building     {_building()}")
    if row.get("prefix"):
        lines += [f"stray        {stray.line()}" for stray in strays.scan(prefix=Path(row["prefix"]), limits=strays.NOW)]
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
    return [stray.pid for stray in strays.scan(prefix=Path(row["prefix"]), limits=strays.NOW) if stray.kind == "older runtime"]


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
    flag("--agent", default="", help="workspace agent the command is attributed to and the outcome is posted as (default: the environment's)"),
]

GROUP = Group("poolhouse runtime", "Build, verify and select the installed runtime from the source checkout; status; rollback.")
GROUP.add("ensure", _reported(_ensure), help="make the checkout's commit the selected runtime", options=[
    *COMMON, flag("--ref", default="HEAD"),
    flag("--hook-refresh", action="store_true", help=argparse.SUPPRESS),
    flag("--automatic-from", default="", help=argparse.SUPPRESS),
    flag("--decided", action="store_true", help=argparse.SUPPRESS),
    flag("--boundary-wait", type=float, default=runtime_git.BOUNDARY_WAIT_S,
         help="seconds to wait for another cutover to finish; the refusal names who holds the boundary"),
    flag("--force", action="store_true", help="rebuild even when held or current"),
    flag("--allow-unmerged", action="store_true", help="deploy the exact source commit using its standing independent approval"),
    flag("--review-branch", default="", help="the reviewed branch (default: find a standing review of the exact commit)"),
    flag("--background", action="store_true", help="return at once; build in a detached process that follows the tip"),
    flag("--no-update", action="store_true", help="do not first bring a device that is behind its pool onto the pool's build")])
GROUP.add("update", _reported(_update), help="bring this device onto the newest build now; an agent's call waits for the daily update",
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
