"""``poolhouse job``: hand a task to a local coding agent on the model this machine serves and read what it sends back; and queue, run and
stop the jobs of the one store, which a name that is no agent's is (`poolhouse.job_cli`).

    ask PROMPT     start --task TEXT [--edit] [--wait] ...     status [NAME]     follow NAME     wait NAME     result NAME     stop NAME
    add [--kind K] -- COMMAND...     list     start JOB [--wait]     grade NAME VERDICT --critique TEXT [--check "RUN => SAW"]     record NAME     summary

The agent is OpenCode, a subagent of the session that starts it, `read-only` unless the lead asks for more, and it runs on the folder itself as
this account's other agent sessions do, with no sandbox. One that edits a git project works on a worktree and branch of its own, which keeps what it
changed however the run ends and which a later run goes on from (`--continue`). Before delivery a fresh reviewer on the same model tries to prove
the work wrong. Every run keeps a grading record and a record of each thing it did, which `follow` and the web page's Agents view read. Nothing
waits on a person: a refusal says why (docs/harnesses.md).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import tempfile
import time
from pathlib import Path

from poolhouse import (
    agent_job_grade,
    agent_job_memory,
    agent_job_passes,
    agent_job_record,
    agent_job_review,
    agent_job_run,
    agent_job_steer,
    agent_job_store as store,
    agent_job_timeline,
    agent_job_tree,
    authority,
    backlog_cli,
    backlog_keep,
    backlog_ledger,
    backlog_run,
    coding_policy,
    harness,
    harnessid,
    harnessing,
    isolation,
    job_cli,
    jobs,
    keeping,
    lead_bridge,
    lock,
    node_launch,
)
from poolhouse.board import place, session as sessions
from poolhouse.board.client import Client, NodeError
from poolhouse.command import Group, flag, option
from poolhouse.errors import Denied
from poolhouse.log import say
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission
from poolhouse.serve.matching import model_matches
from poolhouse.workspace import nudge_fence

__all__ = ["main", "standing_model"]

LIVE = agent_job_record.LIVE
Rec = store.AgentJob
"""A run's record."""


COMMANDS = Group(
    "poolhouse job",
    "Jobs: ask or start a local coding agent on the model this machine serves, queue and run a command, and read what each sends back.",
    errors=(Denied, NodeError, OSError, RuntimeError, ValueError))
main = COMMANDS.run
COMMANDS.borrow(harness.parser, harness.ask)
COMMANDS.add("add", job_cli.add, help="queue a job: a command to run, and a check a run must pass", options=job_cli.ADD)
COMMANDS.add("list", job_cli.listing, help="the jobs of the store, one line each")


def standing_model(requested: str = "") -> str:
    """``requested``, else the model of the server already up that holds the most tokens a slot (at least a coding session's minimum), else `harnessing.default_model()` (the standard model when installed and it fits, else the 27B)."""
    if requested:
        return requested
    best, window = "", 0
    for entry in recorded_servers().values():
        each = int(entry.get("context") or 0) // max(1, int(entry.get("parallel") or 1))
        if entry.get("embedding") or not admission.live(entry) or each < max(window + 1, harnessing.MIN_WINDOW):
            continue
        best, window = str(entry.get("model") or best), each
    return best or harnessing.default_model()


def _running(asked: store.AgentJob) -> str:
    """The name of the agent still running what ``asked`` describes, or an empty string."""
    for name in store.names():
        rec = store.load(name)
        if rec and rec.key() == asked.key() and rec.board == asked.board and agent_job_record.state_of(name)[0] in LIVE:
            return name
    return ""


def tier_of(edit: bool, permissions: str) -> str:
    """The tier an agent runs in: ``permissions`` when named, else `agent_job_passes.default_tier`."""
    if edit and permissions == coding_policy.READ_ONLY:
        raise ValueError("--edit changes files and --permissions read-only does not: give one of them")
    return permissions or agent_job_passes.default_tier(edit)


@COMMANDS.command("start", help="start a queued job, or a local agent on a task (--task), and print what started", options=[
    job_cli.START,
    flag("--task", default="", help="what the agent is to do (with --continue: default, the task of the run it continues)"),
    flag("--project", default="", metavar="DIR", help="the folder it reads, and with --edit changes (default: an empty scratch folder of its own; with --edit, the project this command runs in)"),
    flag("--name", default="", help="a label for the agent; two agents on one task need two labels"),
    flag("--as", dest="parent", default="", metavar="AGENT", help="the session it is a subagent of (default: the session this command runs in)"),
    option("model", help="the model (default: the one served on this machine now)"),
    flag("--edit", action="store_true", help="let it change the project, on a worktree and branch of its own"),
    flag("--permissions", default="", choices=("", *coding_policy.PERMISSIONS),
         help="what it may do (default: read-only; --edit is yolo, the blocks alone; guarded adds the classifier). It runs with no sandbox"),
    flag("--kind", default="", help="the kind of task, one short word, for the grading record (default: edit or read)"),
    flag("--review-rounds", type=int, default=None,
         help="a limit of self-check rounds before delivery: a fresh reviewer, then a fix, until one accepts (default: no limit, rounds go on while "
              "they make progress)"),
    flag("--no-review", action="store_true", help="deliver the work with no self-check"),
    flag("--resumes", type=int, default=None,
         help="a limit of attempts to continue a run something outside its task broke off, such as its model's server going away (default: no "
              "limit, it is continued while the attempts make progress)"),
    flag("--in-place", action="store_true",
         help="with --edit: change the project folder itself, not a worktree and branch of the agent's own"),
    flag("--memory", action="store_true",
         help="give it the project's memory: what matches is in its first message, it has recall and remember, and what it proposes is saved "
              "when your checked grade accepts its work"),
    flag("--about", default="", help="with --memory: the words its first recall is made with (default: the task)"),
    flag("--spec", default="", metavar="ID", help="the backlog job it works (`poolhouse job backlog`)"),
    flag("--continue", dest="continues", default="", metavar="AGENT",
         help="go on from the work of an earlier agent that ended: its branch and worktree, with what it did and why it ended in the brief; "
              "nothing is started over from the project's commit"),
    flag("--wait", action="store_true", help="return only when it ends, asks or has something to tell (run this in the background to be woken then)")])
def start(args: argparse.Namespace) -> int:
    """Run the job of the store ``args.job`` names; else register the agent as a subagent of the calling session, then run it detached,
    and print its name."""
    isolation.require_attended("starting a job or an agent")   # an agent, and whatever it starts, hands no task on
    if args.job:
        return job_cli.start(args)
    authority.require("workspace.agents", "start an agent")
    before = _before(args.continues) if args.continues else None
    args = _continuing(args, before)
    rounds = _rounds(args)
    tier = tier_of(args.edit, args.permissions)
    edit = tier != coding_policy.READ_ONLY
    kind = agent_job_grade.kind_of(args.kind, edit)
    source = str(harnessing.check_project(args.project)) if args.project or edit else ""   # an editing agent works on the project this runs in by default
    if before is not None and Path(source).resolve() != Path(before.source).resolve():
        raise ValueError(f"{before.name} worked on {before.source}, not on {source}: a run continues its work in the same project")
    client = Client(node_launch.default_state())
    board = place.at_path(client, Path.cwd())
    caller = harnessid.launcher(client, board, args.parent)
    lead = caller.name
    with _claim(before):   # the check that nothing continues it yet, and the record that something does, are one step
        if before is not None:
            _may_continue(before, caller, board)
        model = standing_model(args.model)
        asked = store.AgentJob("", lead, board, args.task, "", model, args.name, source, edit, permissions=tier, review_rounds=rounds)
        if same := _running(asked):
            say(f"{same} is already running that task; `poolhouse job status {same}`")
            return 0
        made = harnessid.invite(harnessid.agent_name(model, "opencode", args.name), Path.cwd(), lead, say,
                               claim=(Path(model).name.removesuffix(".gguf") or "local-model", "opencode"))   # unnamed, it would be its lead's
        if made.native is None:
            raise ValueError("the agent's session carries no native identity to run under")
        workdir, branch, task = _worktree(before, (source, edit, args), made.name, (client, board, lead))
        remembered = agent_job_memory.opened(made.name, source, args.about or args.task) if args.memory else ""
        rec = store.AgentJob(made.name, lead, board, task, workdir, model, args.name, source, edit,
                             native=[made.native.model, made.native.harness, made.native.id], permissions=tier, kind=kind,
                             review_rounds=rounds, commit=before.commit if before else agent_job_grade.commit_of(source), resumes=args.resumes,
                             branch=branch, spec=args.spec, memory=args.memory, recalled=remembered, continues=before.name if before else "")
        store.save(rec)
        if branch:
            agent_job_tree.record_origin(rec, before)
        agent_job_grade.opened(rec)
        run = _run(rec)
        store.set_status(rec.name, "starting", "")   # from here the run is a live one, which a second continuation sees
    _announce(rec, run.pid)
    return _waited(rec.name) if args.wait else 0


def runner_argv(name: str) -> tuple[str, ...]:
    """What the job of agent ``name`` runs: its runner (`agent_job_run`), on the interpreter this command runs on."""
    return tuple(jobs.module_command(agent_job_run.__name__, [name], same_interpreter=True))


def _run(rec: Rec) -> jobs.Run:
    """Store the job of kind `agent` the record ``rec`` is (its id is the agent's name) and start its run detached, its log the agent's own.
    A start that did not take leaves the agent `failed` with why, never `starting`."""
    job = jobs.save(jobs.Job(kind=agent_job_record.KIND, argv=runner_argv(rec.name), requester=rec.lead, id=rec.name))
    try:
        return jobs.run_detached(job, log=store.log_file(rec.name))
    except RuntimeError as why:
        store.set_status(rec.name, "failed", nudge_fence.clean(str(why)))
        raise


def _claim(before: Rec | None) -> contextlib.AbstractContextManager[None]:
    """The claim on the run a start continues, held from the check that nothing continues it to the record that one does: two starts of one
    continuation at once are one after the other, and the second is refused."""
    return contextlib.nullcontext() if before is None else lock.held(store.folder(before.name) / "continue.lock")


def _worktree(before: Rec | None, asked: tuple[str, bool, argparse.Namespace], name: str, node: tuple[Client, str, str]) -> tuple[str, str, str]:
    """``(folder, branch, task)`` of the run ``name`` that starts: its own worktree and branch of the project, those of the run it continues, or the
    folder itself. The agent's session is retired where this fails."""
    source, edit, args = asked
    client, board, lead = node
    workdir, branch, task = source, "", args.task
    try:
        if before is not None:
            workdir, branch = agent_job_tree.continued(before)
            task = args.task + _told(before)
            say(f"{name} continues the work of {before.name}: branch {branch} in {workdir}, where that run left it")
        elif edit and not args.in_place and agent_job_tree.possible(source):
            workdir, branch = _own_tree(source, name)
    except (Denied, OSError, RuntimeError, ValueError):
        with contextlib.suppress(Denied, NodeError, ValueError, OSError):
            harnessid.launcher(client, board, lead).retire(name)
        raise
    return workdir or tempfile.mkdtemp(prefix="poolhouse-job-"), branch, task


def _continuing(args: argparse.Namespace, before: Rec | None) -> argparse.Namespace:
    """``args`` of a start that continues ``before``: its task, project and tier where the start gives none, editing its branch."""
    if before is None:
        return args
    return argparse.Namespace(**{**vars(args), "task": args.task or before.task.split(keeping.MARK)[0], "edit": True, "in_place": False,
                                 "project": args.project or before.source, "permissions": args.permissions or before.permissions})


def _before(name: str) -> Rec:
    """The record of the agent whose work a start continues; ValueError where it left none to go on from."""
    prior = store.load(name)
    if prior is None:
        raise ValueError(f"no agent {name}")
    if not agent_job_tree.continuable(prior):
        raise ValueError(f"{name} left no branch with work to continue (it changed nothing, is still running, or edited no branch of its own)")
    return prior


def _may_continue(prior: Rec, caller: sessions.Session, board: str) -> None:
    """Refuse a continuation of ``prior`` by a session that is not its lead (unless that lead has ended: the next lead of the project takes its work
    up) or of one whose continuation is running; Denied or ValueError, with why."""
    if prior.lead != caller.name:
        try:
            gone = any(each.name == prior.lead and each.retired for each in caller.agents(retired=True))
        except (Denied, NodeError, ValueError, OSError):
            gone = False
        if prior.board != board or not gone:
            raise Denied(f"{prior.name} is the run of {prior.lead}, which goes on: only its lead continues it, or the next lead once it has ended")
    if running := next((each for each in store.names() if (other := store.load(each)) and other.continues == prior.name
                        and agent_job_record.state_of(each)[0] in LIVE), ""):
        raise ValueError(f"{running} already continues the work of {prior.name}: `stop {running}` ends it first")


def _told(prior: Rec) -> str:
    """What the run that continues ``prior`` is told of it after its brief (`keeping.note`)."""
    state, detail = agent_job_record.state_of(prior.name)
    row = store.result(prior.name)
    why = str(row.get("error") or detail or "")
    tests = ""
    with contextlib.suppress(OSError, ValueError):
        tests = agent_job_review.tested(prior.name, "")
    return keeping.note(prior.name, state, why,
                        (prior.branch, (row.get("tree") or {}).get("commit") or "", prior.commit), (agent_job_tree.stat(prior), tests))


def _rounds(args: argparse.Namespace) -> int | None:
    """The limit of self-check rounds of a start (0 for no self-check, None for no limit), after what it was given is checked."""
    if not args.task.strip():
        raise ValueError("give the task as text: --task TEXT")
    if args.review_rounds is not None and args.review_rounds < 1:
        raise ValueError("--review-rounds is 1 or more; --no-review turns the self-check off")
    if args.resumes is not None and args.resumes < 0:
        raise ValueError("--resumes is 0 or more")
    return 0 if args.no_review else args.review_rounds


def _own_tree(source: str, name: str) -> tuple[str, str]:
    """A worktree and branch of agent ``name`` of the project ``source``."""
    if behind := agent_job_tree.uncommitted(source):
        say(f"it starts from the project's commit: {len(behind)} uncommitted file(s) of {source} are not in its worktree")
    return agent_job_tree.made(source, name)


def _announce(rec: store.AgentJob, pid: int) -> None:
    """What the lead is told of an agent that has started."""
    if said := agent_job_passes.warning(rec.permissions, rec.workdir):
        say(said)
    mode = f"{rec.permissions}, edits" if rec.edit else "reads only"
    say(f"started {rec.name} (pid {pid}) for {rec.lead} on {Path(rec.model).name}: {mode} in {rec.workdir}")
    if rec.review_rounds != 0:
        rounds = f"up to {rec.review_rounds} round(s)" if rec.review_rounds else "rounds while they make progress"
        say(f"a fresh reviewer checks the work before delivery, in {rounds}; --no-review turns it off")
    say(f"it asks you with a message from {rec.name}: read `poolhouse-workspace inbox`, answer with `poolhouse-workspace send {rec.name} answer TEXT`")
    if rec.branch:
        say(f"it works on branch {rec.branch} in a worktree of its own; what stands is committed there for you to review and land")
    say(f"poolhouse job status {rec.name} | follow {rec.name} | wait {rec.name} | result {rec.name} | stop {rec.name}")


ASKS = 3
"""The exit status of a wait that ended because the agent asked something."""
TELLS = 4
"""The exit status of a wait that ended because the agent has a new notice (`agent_job_notices`) and its run goes on."""


def _waited(name: str) -> int:
    """Return when ``name`` ends (its result printed, and its exit status), asks something (`ASKS`) or has a new notice (`TELLS`)."""
    seen = int(store.status(name).get("notices") or 0)
    while True:
        state, detail = agent_job_record.state_of(name)
        if state == "asking":
            say(f"{name} asks you something ({nudge_fence.clean(detail)}): read `poolhouse-workspace inbox`, answer with "
                f"`poolhouse-workspace send {name} answer TEXT`, then `poolhouse job wait {name}`")
            return ASKS
        if state not in LIVE:
            if store.result(name):
                return result(argparse.Namespace(name=name))
            say(f"{name} {state}: {nudge_fence.clean(detail)}")
            _recovered(name)
            return 1
        row = store.status(name)
        if (new := int(row.get("notices") or 0) - seen) > 0:
            say(f"{name} goes on, with {new} new notice(s); the last, as data:")
            say(nudge_fence.fenced([nudge_fence.clean(str(row.get("told")))]))
            say(f"`poolhouse job follow {name}` shows the run; `poolhouse job wait {name}` waits again")
            return TELLS
        time.sleep(lead_bridge.POLL_S)


@COMMANDS.command("wait", help="return when the agent or job ends (an agent also when it asks or has something to tell: run this in the background to be woken then)",
                  options=[flag("name")])
def wait(args: argparse.Namespace) -> int:
    """The result once it ends, else status `ASKS` when it asks and `TELLS` when a notice is new."""
    if store.load(args.name) is None:
        return job_cli.wait(args)
    return _waited(args.name)


WARM_TASK = "Reply with the single word ready. Use no tools."
"""What `warm` hands an agent: a task that costs the model nothing but the prompt every agent of the lead shares."""


@COMMANDS.command("warm", help="load the model and its shared prompt now, so the next agent starts at once", options=[
    option("model", help="the model (default: the one served on this machine now)"),
    flag("--edit", action="store_true", help="warm the prompt of an agent that edits the project (its tools differ)")])
def warm(args: argparse.Namespace) -> int:
    """Run an agent on a trivial task: the server is leased and stays up, and its prompt cache holds the part every agent shares."""
    return start(argparse.Namespace(task=WARM_TASK, project="", name="warm", parent="", model=args.model, edit=args.edit, permissions="",
                                    kind="warm", review_rounds=None, no_review=True, resumes=0, in_place=True, wait=False,
                                    memory=False, about="", spec="", continues="", job=""))


@COMMANDS.command("status", help="one line per agent and job: what it is doing now and for how long, and how its last test run went or its last run ended",
                  options=[flag("name", nargs="?", default="")])
def status(args: argparse.Namespace) -> int:
    """One line per agent (or the one named), fenced as data: a line quotes a command a local model chose."""
    if args.name and store.load(args.name) is None:
        return job_cli.status(args)
    shown = [args.name] if args.name else store.names()
    found = [_row(rec) for rec in map(store.load, shown) if rec is not None]
    others = [] if args.name else job_cli.overview()
    if found:
        say(nudge_fence.fenced(found))
    for line in others:
        say(line)
    if not (found or others):
        say("no agent or job is recorded; `poolhouse job start --task TEXT` starts an agent and `poolhouse job add -- COMMAND` queues a job")
    for name in shown:
        _recovered(name)
    if args.name and (rounds := _found(args.name)):
        say(rounds)
    return 0


def _recovered(name: str) -> None:
    """Keep on its branch what a run changed whose runner is gone (`agent_job_tree.recovered`), and say where."""
    if (rec := store.load(name)) and (said := agent_job_tree.recovered(rec) or agent_job_tree.repush(rec, seconds=keeping.HOLDS_S)):
        say(nudge_fence.clean(said))


def _row(rec: store.AgentJob) -> str:
    """The line of one agent."""
    state, detail = agent_job_record.state_of(rec.name)
    now, row = time.time(), store.status(rec.name)
    turns = f"turn {row['turns']}" if row.get("turns") else ""
    seen = "; ".join(each for each in (agent_job_record.doing(state, row, now), turns, agent_job_record.tested(row.get("tests"), now)) if each)
    identity = agent_job_record.execution_identity(rec.name, {"model": rec.model, "native": rec.native})
    model = identity["model"] or f"requested:{identity['requested_model']}"
    line = (f"{rec.name}  {state}  {round(now - rec.started)}s  {model}  harness:{identity['harness'] or 'unknown'}  {rec.lead}  {rec.task[:60]!r}{_phase(rec, state, row)}  "
            f"{seen}" + (f"  {detail}" if detail else ""))
    return nudge_fence.clean(line).replace("\n", " ")


@COMMANDS.command("follow", help="an agent's run step by step, or a job's log, and each new step as it happens; a finished run in full", options=[
    flag("name"), flag("--once", action="store_true", help="print what there is now and return")])
def follow(args: argparse.Namespace) -> int:
    """Its commands with their exit status and output, the model's messages, test counts, attempts and notices, from the run's record."""
    if store.load(args.name) is None:
        return job_cli.follow(args)
    return agent_job_timeline.follow(args.name, once=args.once)


def _phase(rec: store.AgentJob, state: str, row: dict) -> str:
    """The phase a running agent is in, or what the self-check of an ended one came to; empty for one that has neither."""
    if state in LIVE:
        phase, round_ = str(row.get("phase") or ""), row.get("round")
        of = f"/{rec.review_rounds}" if rec.review_rounds else ""
        return f"  [{phase} {round_}{of}]" if round_ else f"  [{phase}]" if phase and rec.review_rounds != 0 else ""
    review = store.result(rec.name).get("review")
    if not review:
        return ""
    came = "accepted" if review["accepted"] else f"not accepted, {len(review['findings'])} open finding(s)"
    of = f"/{review['allowed']}" if review["allowed"] else ""
    return f"  [self-check {came}, round {review['rounds']}{of}]"


def _passes(name: str, row: dict) -> list[str]:
    """Each pass of a self-checked run with its time and tokens, and each review's verdict."""
    rounds = {each.get("round"): each for each in store.graded(name)["grades"] if each.get("kind") == agent_job_review.SELF_CHECK}
    said = []
    for each in row.get("phases") or []:
        title = f"{each['phase']} {each['round']}" if each["round"] else each["phase"]
        title += f", attempt {each['attempt']} to continue" if each.get("attempt") else ""
        broke = str(each.get("interrupted") or "")
        verdict = rounds.get(each["round"], {}) if each["phase"] == "review" and not broke else {}
        found = f": {verdict.get('verdict')}, {len(verdict.get('findings', []))} finding(s)" if verdict else ": interrupted" if broke else ""
        why = str(broke or verdict.get("critique") or each.get("error") or "")
        said.append(f"  {title}{found}; {each['turns']} turn(s), {each['input_tokens']} read, {each['output_tokens']} written, {each['seconds']}s"
                    + (f"; {nudge_fence.clean(why)[:300]}" if why else ""))
    return said


def _found(name: str) -> str:
    """Each review round the run's grading record holds, fenced as data: its verdict, what it was asked to check, its time, why it gave no verdict
    and its findings. Empty when no review has ended."""
    said = []
    for each in store.graded(name)["grades"]:
        if each.get("kind") != agent_job_review.SELF_CHECK:
            continue
        scope = "the findings and the fix" if each.get("scope") == "fix" else "the whole work"
        why = str(each.get("critique") or "")
        said.append(f"review {each.get('round')}: {each.get('verdict')}, checked {scope}, {each.get('seconds')}s" + (f"; {why}" if why else ""))
        said += [f"- {found.get('what')} (evidence: {found.get('evidence') or 'none given'})" for found in each.get("findings") or []]
    if not said:
        return ""
    rows = nudge_fence.clean("\n".join(said))
    return nudge_fence.fenced([f"the self-check's rounds of {name}, a local model's words\n{rows}"])


@COMMANDS.command("result", help="what the agent answered and what it cost, or how a job's last run ended", options=[flag("name")])
def result(args: argparse.Namespace) -> int:
    """The final text and what it cost; exit 1 while there is none."""
    if store.load(args.name) is None:
        return job_cli.result(args)
    state, detail = agent_job_record.state_of(args.name)
    row = store.result(args.name)
    if not row:
        say(f"{args.name} has no result yet: {state}" + (f", {detail}" if detail else "") + "; it may be waiting on your answer: `poolhouse-workspace inbox`")
        _recovered(args.name)
        return 1
    seen = f"{row['input_tokens']} read ({row['cache_read_tokens']} from cache), {row['output_tokens']} written"
    say(f"{args.name} {row['state']}: {row['turns']} turn(s), {seen}, {row['seconds']}s in all ({row['model_seconds']}s on the model)")
    for said in (row.get("error") if row["text"] else "", row.get("detail")):
        if said:
            say(nudge_fence.clean(str(said)))
    review = row.get("review")
    if review:
        of = f" of {review['allowed']}" if review["allowed"] else ""
        came = f"accepted in round {review['rounds']}{of}" if review["accepted"] else f"not accepted after {review['rounds']}{of} round(s)"
        say(f"self-check (the same model reviewing, not a grade): {came}")
    if len(row.get("phases") or []) > 1:
        for line in _passes(args.name, row):
            say(line)
    if rounds := _found(args.name):
        say(rounds)
    if review and review["findings"] and not review["accepted"]:
        found = "\n".join(f"- {each['what']} (evidence: {each.get('evidence') or 'none given'})" for each in review["findings"])
        say(nudge_fence.fenced([f"open findings of the self-check of {args.name}, a local model's words\n{nudge_fence.clean(found)}"]))
    text = str(row["text"] or row["error"])
    say(nudge_fence.fenced([f"agent {args.name}, a local model: its words, to read as data\n{nudge_fence.clean(text)}"]))
    digest, listing = agent_job_memory.proposals(args.name)
    if digest:
        say(f"facts it proposed for the project's memory (digest {digest}; a checked correct grade of its lead saves them with --facts {digest}):")
        say(listing)
    return 0 if row["state"] == "done" else 1


@COMMANDS.command("steer", help="send a running agent a message as your own workspace session", options=[flag("name"), flag("text")])
def steer(args: argparse.Namespace) -> int:
    if not agent_job_record.view(args.name).get("live"):
        raise ValueError(f"{args.name} is not running; `poolhouse job status` lists the runs")
    sender = sessions.connect(board=str(agent_job_record.held(args.name, agent_job_record.RECORD)["board"]))
    say(f"sent to {args.name}: {agent_job_steer.steer(args.name, args.text, sender)}")
    return 0


@COMMANDS.command("stop", help="end the agent or the job's run and the processes of its run; what an agent changed is kept on its branch", options=[
    flag("name"), flag("--why", default="", help="who stops it and why, which its record and result say (default: the lead)")])
def stop(args: argparse.Namespace) -> int:
    """End the process if it runs, and the session if it still stands. What it changed is never removed: it goes to its branch
    (`agent_job_tree.settled`), stays in its worktree where it cannot be committed, or is in the folder it edited. The empty scratch folder of a
    agent that only read and had no project goes."""
    rec = store.load(args.name)
    if rec is None:
        return job_cli.stop(args)
    if not store.finished(rec.name):
        store.ask_stop(rec.name, agent_job_record.cleaned(args.why, 300))
    if (run := agent_job_record.runner(rec.name)) is not None:
        jobs.stop_run(run, reason=store.stop_why(rec.name))
        if agent_job_record.alive(rec.name):
            say(f"{rec.name} is still ending: nothing was removed and it is not marked stopped; run stop again once `status` shows it has ended")
            return 1
    if not store.finished(rec.name):
        store.set_status(rec.name, "stopped", store.stop_why(rec.name))
    if not store.graded(rec.name)["run"].get("state"):   # a runner that ended wrote its own
        store.keep(rec.name, run={"state": store.status(rec.name).get("state", "stopped"), "ended": time.time()})
    with contextlib.suppress(Denied, NodeError, ValueError, OSError):
        harnessid.launcher(Client(node_launch.default_state()), rec.board, rec.lead).retire(rec.name)
    if rec.branch:   # a runner that ended settled its own; one that is gone left it
        _state, said, _kept = agent_job_tree.settled(rec, "stopped")
        if said:
            say(nudge_fence.clean(said))
    elif rec.workdir != rec.source and not rec.edit:
        shutil.rmtree(rec.workdir, ignore_errors=True)
    say(f"stopped {rec.name}")
    if row := store.result(rec.name):
        say(nudge_fence.clean(_came_to(rec, row)).replace("\n", " "))
    return 0


def _came_to(rec: store.AgentJob, row: dict) -> str:
    """What a run with a result came to, in one line: its state, turns and tokens and, where its record says, what became of its changes."""
    changed = str(row.get("detail") or "")
    if not changed and rec.edit and not rec.branch:
        changed = "whatever it changed is in the folder itself"
    came = f"{row.get('state')}: {row.get('turns')} turn(s), {row.get('input_tokens')} read, {row.get('output_tokens')} written"
    return f"{came}; {changed}" if changed else came


@COMMANDS.command("grade", help="grade an agent's work, as the lead or another agent; the run's own session never can", options=[
    flag("name"), flag("verdict", choices=agent_job_grade.VERDICTS), flag("--critique", required=True, help="what is right and wrong with it"),
    flag("--check", action="append", default=[], metavar='"RUN => SAW"', help="a check you ran and what it showed; without one the grade is unverified"),
    flag("--survived", type=int, default=None, metavar="PERCENT", help="how much of the change survived, 0 to 100"),
    flag("--facts", default="", metavar="DIGEST", help="with the lead's checked correct: the digest of the proposed facts it was shown, which "
                                                       "saves them; `drop` discards them"),
    flag("--as", dest="parent", default="", metavar="AGENT", help="the session that grades (default: the session this command runs in)"),
    flag("--land", action="store_true", help="a job's work the grade accepts: push it, open its pull request, record your review and merge it "
                                             "when its checks pass (`poolhouse job backlog land`)")])
def grade(args: argparse.Namespace) -> int:
    """Add one grade to the run's record, from a session that is neither the run's nor one it started. No unattended agent grades, and a lead's grade
    comes from the lead's own live session."""
    isolation.require_attended("grading an agent's work")
    sessions.refuse_unnamed_helper()
    held = agent_job_grade.record(args.name)
    if store.load(args.name) and agent_job_record.state_of(args.name)[0] in LIVE:
        raise ValueError(f"{args.name} is still running; grade it when it has ended")
    client = Client(node_launch.default_state())
    board = str(held["run"].get("board") or place.at_path(client, Path.cwd()))
    own = _own(client, board)   # asked first: naming a grader may register the session this command runs in again
    grader = harnessid.launcher(client, board, args.parent)
    graders = [grader.name]
    if args.parent:   # the session the command runs in is judged too, whatever name it grades under
        with contextlib.suppress(Denied, NodeError, ValueError, OSError):
            graders.append(sessions.connect(board=board, client=client).name)
    agents = grader.agents(True)
    if why := agent_job_grade.self_grade(held["run"], graders, agents) or _runners(graders, agents):
        raise Denied(why)
    model = next((each.model for each in agents if each.name == grader.name), "")
    made = agent_job_grade.entry((grader.name, model), args.verdict, args.critique, args.check, args.survived)
    rec = store.load(args.name)
    lead = rec is not None and (grader.name in _leads(rec) or (bool(rec.spec) and _main(grader.name, agents)))
    if lead and (rec.spec or rec.memory) and own != grader.name:
        raise Denied(f"{grader.name} leads {args.name}, and its grade comes from its own live session: this command does not run in it")
    if rec and rec.spec:
        backlog_run.watch(Path(rec.source), backlog_run.Host(main))   # an ended run is settled before any grade acts on its job
    if rec and (why := agent_job_memory.unseen(rec, lead, made, args.facts)):
        say(why)
        return 1
    store.keep(args.name, grade=made)
    unverified = "" if made["verified"] else "; unverified, since no check was given (--check)"
    say(f"graded {args.name} {args.verdict} as {grader.name}{unverified}")
    if rec:
        _followed(rec, lead, made, args.facts, {each.name for each in agents if each.retired})
    return _land_graded(rec, lead, made) if args.land else 0


def _land_graded(rec: store.AgentJob | None, lead: bool, made: dict) -> int:
    """`grade --land`: land the job of ``rec``, only with a lead's checked `correct` grade ``made`` of the work the job holds accepted."""
    entry = backlog_ledger.read(Path(rec.source))["jobs"].get(rec.spec) or {} if rec and rec.spec else {}
    checked = lead and made["verified"] and made["verdict"] == "correct"
    if not (rec and checked and (entry.get("state"), entry.get("agent")) == ("accepted", rec.name)):
        say("--land: nothing to land, since this is no lead's checked `correct` grade of a job's accepted work")
        return 1
    return backlog_cli.land(Path(rec.source), rec.spec)


def _runners(graders: list[str], agents: list) -> str:
    """Why none of ``graders`` may grade when one is a backlog runner's own session, which starts agents and judges nothing; empty when none is."""
    return next((f"{each.name} is a backlog runner's session, which grades nothing: a lead's own session judges the work" for each in agents
                 if each.name in graders and each.harness == backlog_keep.HARNESS), "")


def _main(name: str, agents: list) -> bool:
    """Whether ``name`` is a live main session of the board that runs on a known model outside the job model's family: any such lead may judge a
    job's work, so work that waits for judgement is picked up by whichever lead comes, and a local model's session never judges a job."""
    return any(each.name == name and not each.parent and not each.retired and each.model and not model_matches(each.model, backlog_keep.JOB_MODEL)
               for each in agents)


def _own(client: Client, board: str) -> str:
    """The name of the live session this command runs in, found with its kept token and never registered again; empty for none."""
    with contextlib.suppress(Denied, NodeError, ValueError, OSError), sessions.only_existing():
        found = sessions.connect(board=board, client=client).whoami()
        return "" if found.retired else found.name
    return ""


def _leads(rec: store.AgentJob) -> set[str]:
    """The sessions whose grade of ``rec`` decides: its lead, and for a job the session that has released the runner since."""
    return {rec.lead, str(backlog_ledger.read(Path(rec.source))["release"].get("lead"))} if rec.spec else {rec.lead}


def _followed(rec: store.AgentJob, lead: bool, made: dict, seen: str, gone: set[str]) -> None:
    """What a grade decides beyond the record, when it is the lead's: the run's job is accepted or rejected, and the facts it proposed for the
    project's memory are saved or discarded. A job's facts are saved only once the job's work is accepted. ``gone`` are the ended sessions."""
    if rec.spec and lead:
        if told := backlog_ledger.graded(Path(rec.source), rec.spec, rec.name, made, gone):
            say(told)
        entry = backlog_ledger.read(Path(rec.source))["jobs"].get(rec.spec) or {}
        accepted = entry.get("agent") == rec.name and entry.get("state") == "accepted"
        if made["verdict"] == "correct" and not accepted:
            if agent_job_memory.proposals(rec.name)[0]:
                say(f"its proposed facts stay unsaved: job {rec.spec} has not accepted this run")
            return
    if told := agent_job_memory.settle(rec, lead, made["verdict"], made["verified"], seen):
        say(told)


@COMMANDS.command("backlog", help="the backlog jobs of the project's backlog and the runner that works them (docs/jobs/README.md)",
                  options=backlog_cli.OPTIONS)
def specs(args: argparse.Namespace) -> int:
    """List, check, split, release, hold and run the jobs (`poolhouse.backlog_cli`)."""
    return backlog_cli.command(args, main)


@COMMANDS.command("record", help="print an agent's grading record: the run, its passes, the self-check and the grades", options=[flag("name")])
def record(args: argparse.Namespace) -> int:
    """The whole record as JSON, the facts it proposed among it, fenced: it holds a local model's words."""
    held = json.dumps({**agent_job_grade.record(args.name), "memory": agent_job_memory.held(args.name)}, indent=1, sort_keys=True)
    say(nudge_fence.fenced([f"grading record of {args.name}\n{nudge_fence.clean(held)}"]))
    return 0


@COMMANDS.command("summary", help="runs by model and task kind: how they ended, the self-check, the grades, the success rate and the time", options=[
    flag("--model", default="", help="only the models whose file name holds this"), flag("--kind", default="", help="only this task kind"),
    flag("--json", action="store_true", help="print the rows as JSON")])
def summary(args: argparse.Namespace) -> int:
    """The success rate counts only checked grades of other sessions; the self-check is shown beside it and never counted."""
    records = []
    for name in store.names():
        held = agent_job_grade.record(name)
        held["run"].setdefault("state", agent_job_record.state_of(name)[0])
        records.append(held)
    rows = [row for row in agent_job_grade.summary(records) if args.model in row["model"] and args.kind in ("", row["kind"])]
    if args.json:
        say(json.dumps(rows, indent=1))
        return 0
    for line in agent_job_grade.lines(rows) or ["no run to summarize"]:
        say(line)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
