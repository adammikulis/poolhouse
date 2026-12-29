"""The backlog runner: when the served model is free it takes the next ready job, runs it as an agent on a branch of its own, and records the result.
One at a time on a device, and with no session open: nothing it does waits for a lead to be live.

It is held until a lead releases it, runs the jobs that release recorded and those landed on the development branch since by a reviewed pull
request, and takes a paused tier only when the release names it. It runs a job on any computer, from the project's folder, as a subagent of its
own session on the board (`backlog_keep.runner_session`). Only after someone else was seen with the model does it leave
it to them for `IDLE_S`. With no server up it asks the broker for the job model, and gives that lease back to anyone else who asks and whenever no
job is ready. An ended run waits for review only when its commit stays within the job and the job's check passes, run again here
(`backlog_check`). A lead grades (`backlog_ledger.graded`) and reviews (`backlog_land.propose`); the runner merges once checks pass
(`backlog_land.advance`), runs again on new code between jobs and tells each live lead what waits (`backlog_keep.Teller`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil

from poolhouse import (
    agent_job_queue,
    agent_job_record,
    agent_job_tree,
    backlog,
    backlog_check,
    backlog_keep,
    backlog_land,
    backlog_ledger,
    devbranch,
    harnessing,
    lock,
    runtime_git,
)
from poolhouse.board import session as sessions
from poolhouse.board.jobs import Jobs
from poolhouse.client import counters
from poolhouse.errors import Error
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission, broker_wire
from poolhouse.serve.broker import BrokerError
from poolhouse.serve.broker_holds import keeping
from poolhouse.serve.manager import measurement_on_the_card
from poolhouse.serve.matching import model_matches
from poolhouse.serve.reclaim import busy_now
from poolhouse.workspace import nudge_fence

__all__ = [
    "IDLE_S",
    "Host",
    "Standing",
    "broker_status",
    "family",
    "landed_as",
    "listing",
    "needs",
    "outcome",
    "pause",
    "queued",
    "rest",
    "run",
    "spec_digest",
    "standing",
    "step",
    "tier_number",
    "watch",
]

IDLE_S = 60.0
"""The seconds a model someone else was seen using is left to them before a job starts: a minute covers the gap between one client's calls, so a
job is not started only to be stopped and its work lost. A model nobody else was seen with is taken at once."""
POLL_S = 10.0
TELL_EVERY = 30
"""Looks between tellings of what waits for a lead when nothing has changed, so a lead that comes later is told too."""
CANARY = "sentinel-canary"
"""The label of the broker's lease for its canary check of a served model."""
UNUSING = ("poolhouse serve up ", CANARY)
"""How a holder that is nobody's use of the model is labelled: a `poolhouse serve up` that waits on its server asks it nothing, and the broker's
canary check is Poolhouse's own. A server left up holds itself (its holder's process is the server's), which is no use either."""
DEFERRED = "llamacpp:requests_deferred"
UNAVAILABLE = (BrokerError, OSError, RuntimeError, ValueError)


def queued(base_url: str) -> int:
    """The requests waiting for a slot on the server at ``base_url``; 0 where it does not say."""
    for line in counters.metrics_text(base_url).splitlines():
        name, _, value = line.partition(" ")
        if name == DEFERRED:
            return int(float(value)) if value.replace(".", "", 1).isdigit() else 0
    return 0


def family(pid: int) -> set[int]:
    """``pid`` and every process below it: an agent's runner, and on Windows the interpreter a virtual environment's launcher starts under it,
    which is the process that holds the model's lease. Empty for no process."""
    if not pid:
        return set()
    found = {pid}
    with contextlib.suppress(psutil.Error, OSError):
        found |= {each.pid for each in psutil.Process(pid).children(recursive=True)}
    return found


def broker_status() -> dict[str, Any]:
    """What the machine's broker holds. One is started where none answers, as every caller that needs one does (a replaced broker leaves its
    servers to the next one, which takes them in); starting it loads no model."""
    return broker_wire.status(start=True)


def rest(seconds: float, pid: int = 0) -> None:
    """Wait ``seconds``, or only until process ``pid`` ends where one is named; one already gone cuts nothing short."""
    if pid:
        try:
            psutil.Process(pid).wait(timeout=seconds)
            return
        except psutil.TimeoutExpired:
            return
        except (psutil.Error, OSError):
            pass
    time.sleep(seconds)


TITLE = 200
CRITERION = 500
DESCRIPTION = 20000
"""The bounds the board puts on a work request."""


def source_key(spec: backlog.Spec) -> str:
    """The name under which a job is posted, one request a job."""
    return f"backlog:{spec.id}"


def post_job(session: sessions.Session, release: dict[str, Any], root: Path, spec: backlog.Spec) -> dict[str, str]:
    """Post ``spec`` to the board of ``session`` and say whose it is: ``job`` (the board's id for it), ``requester`` (the lead that released the
    runner) and ``claimant`` (the session that works it). The job is assigned to that session, so that no other lead's worker takes it and
    runs it a second time."""
    made = Jobs(session).submit({
        "title": spec.title[:TITLE], "source_key": source_key(spec), "assignees": [str(session.named)],
        "acceptance": [f"`{spec.check}` passes on the work, and the work stays within {', '.join(spec.write)}"[:CRITERION]],
        "description": f"{backlog.FOLDER}/{spec.id}.toml in {root.name}: {spec.row}"[:DESCRIPTION]})
    return {"job": str(made["id"]), "requester": str(release.get("lead") or ""), "claimant": str(session.named)}


@dataclass(slots=True)
class Host:
    """What the runner asks of this computer, and how it starts and stops an agent (`poolhouse job`'s own command line)."""

    start: Callable[[list[str]], int]
    status: Callable[[], dict[str, Any]] = broker_status
    servers: Callable[[], dict[int, dict[str, Any]]] = recorded_servers
    live: Callable[[dict[str, Any]], bool] = admission.live
    measuring: Callable[[], Any] = measurement_on_the_card
    busy: Callable[[str], bool | None] = busy_now
    queued: Callable[[str], int] = queued
    takes: Callable[[str], bool] = harnessing.takes_up
    family: Callable[[int], set[int]] = family
    recheck: Callable[[Path, backlog.Spec, str, str, Path], str] = backlog_check.rerun
    session: Callable[[dict[str, Any], Path], Any] = dataclasses.field(default=None)   # type: ignore[assignment]
    """The runner's own session on the board of a release (`backlog_keep.runner_session`), which its agents are started under."""
    code: Callable[[], str] = backlog_keep.code
    started: str = ""
    """What `code` said when this runner started; a runner whose code has changed since runs again (`reexec`) between jobs."""
    reexec: Callable[[], None] = backlog_keep.reexec
    serve: Callable[[], str] = backlog_keep.serve
    unserve: Callable[[], str] = backlog_keep.unserve
    hold: Callable[[], Any] = backlog_keep.own_hold
    """The runner's own hold on the job model's server (`backlog_keep.serve`, a `holding.Hold`); None for none."""
    land: Callable[[Path], list[str]] = backlog_land.advance
    tell: Callable[[Path, dict[str, str]], list[str]] = dataclasses.field(default=None)   # type: ignore[assignment]
    """Tells each live lead, once, what waits for one (`backlog_keep.Teller`)."""
    post: Callable[[Path, backlog.Spec], dict[str, str]] = dataclasses.field(default=None)   # type: ignore[assignment]
    """Posts a job to the board of the release, as the runner's own session (`post_job`): its board request, requester and claimant."""
    clock: Callable[[], float] = time.time
    """The time of day, which every process of the computer shares: what one sees of the model is timed for all (`backlog_ledger.saw_others`)."""
    sleep: Callable[[float, int], None] = rest
    model: str = backlog_keep.JOB_MODEL
    idle_s: float = IDLE_S

    def __post_init__(self) -> None:
        if self.session is None:
            held: dict[str, Any] = {}
            self.session = lambda release, root: backlog_keep.runner_session(release, root, held)
        if self.tell is None:
            tellers: dict[Path, backlog_keep.Teller] = {}

            def tell(root: Path, news: dict[str, str]) -> list[str]:
                release = backlog_ledger.read(root)["release"]
                if not release:
                    return []
                teller = tellers.setdefault(root, backlog_keep.Teller(lambda: self.session(release, root)))
                return teller.tell(news)

            self.tell = tell
        if self.post is None:
            def post(root: Path, spec: backlog.Spec) -> dict[str, str]:
                release = backlog_ledger.read(root)["release"]
                return post_job(self.session(release, root), release, root, spec)

            self.post = post
        self.started = self.started or self.code()


@dataclass(frozen=True, slots=True)
class Standing:
    """Where one job stands: its state, why, and its entry in the ledger."""

    spec: backlog.Spec
    state: str
    why: str
    entry: dict[str, Any]
    row: backlog.Row | None


def tier_number(row: backlog.Row) -> str:
    """The number a tier's heading starts with, which a release names it by; empty for a heading with none."""
    head = row.tier.split(".", 1)[0]
    return head if head.isdigit() else ""


def spec_digest(root: Path, spec: backlog.Spec) -> str:
    return backlog.digest((root / backlog.FOLDER / f"{spec.id}.toml").read_text(encoding="utf-8"))


def landed_as(root: Path, spec: backlog.Spec) -> str:
    """The digest of ``job``'s file as the development branch on origin holds it: a change that lands there came by a pull request a lead
    reviewed, so a release covers it as it covers the jobs it recorded. Empty where git holds no such file."""
    branch = devbranch.development_branch(root)
    done = runtime_git.run(root, "show", f"refs/remotes/origin/{branch}:{backlog.FOLDER}/{spec.id}.toml",
                           env=runtime_git.environment(account=True), timeout=30)
    return backlog.digest(done.stdout) if done.returncode == 0 else ""


def _state(root: Path, spec: backlog.Spec, entry: dict[str, Any], found: tuple[backlog.Row | None, list[str], set[str], dict[str, Any]],
           ) -> tuple[str, str]:
    row, wrong, ids, release = found
    state = str(entry.get("state") or "")
    if state in ("running", "review", "accepted"):
        return state, str(entry.get("why") or "")
    if wrong or row is None:
        return "invalid", "; ".join(wrong)
    now = spec_digest(root, spec)
    if release and release.get("jobs", {}).get(spec.id) != now and landed_as(root, spec) != now:
        return "unreleased", ("added or changed since the release and not landed on the development branch as it stands; a reviewed pull request "
                              "or `poolhouse job backlog release` releases it")
    if state == "returned" and entry.get("spec") == now:
        return state, str(entry.get("why") or "")
    if row.paused and tier_number(row) not in release.get("tiers", ()):
        return "paused", f"its tier is paused: {row.tier}"
    if waiting := [each for each in spec.after if each in ids]:
        return "waiting", f"after {', '.join(waiting)}"
    return "ready", ""


def standing(root: Path) -> list[Standing]:
    """Every job of the project at ``root`` in backlog order, with where it stands."""
    wrong, ledger, rows = backlog.problems(root), backlog_ledger.read(root), backlog.pending(root)
    found = backlog.ordered(root)
    ids = {spec.id for spec in found}
    out = []
    for spec in found:
        entry = ledger["jobs"].get(spec.id) or {}
        row = backlog.row_of(spec, rows)
        state, why = _state(root, spec, entry, (row, wrong.get(spec.id, []), ids, ledger["release"]))
        out.append(Standing(spec, state, why, entry, row))
    return out


def listing(root: Path) -> dict[str, Any]:
    """The jobs of ``root`` as the commands and the web page show them, kept for the page as it is made. What was kept of accepted work whose job
    has landed (its file is gone) is dropped."""
    backlog_ledger.landed(root, {spec.id for spec in backlog.load(root)[0]})
    ledger, rows = backlog_ledger.read(root), []
    for each in standing(root):
        try:
            tokens = backlog.estimate(root, each.spec).total
        except (OSError, ValueError):
            tokens = 0
        rows.append({"id": each.spec.id, "title": each.spec.title, "state": each.state, "why": each.why,
                     "tier": each.row.tier if each.row else "", "row": each.spec.row, "budget": tokens,
                     **{key: each.entry.get(key) for key in ("agent", "branch", "commit", "peak", "window", "tokens", "memory", "attempts")}})
    broken = [{"id": ident, "title": "", "state": "invalid", "why": "; ".join(why)} for ident, why in backlog.problems(root).items()
              if ident not in {row["id"] for row in rows}]
    shown = {"project": str(root), "at": time.time(), "held": backlog.held(root, ledger), "release": ledger["release"], "jobs": [*rows, *broken]}
    backlog_ledger.publish(shown)
    return shown


def _data(text: object) -> str:
    """``text``, which may hold a local model's words or what its work printed, fenced as data."""
    return nudge_fence.fenced([nudge_fence.clean(text)])


def _quoted(text: object) -> str:
    """``text`` as a notice sent to a lead quotes it: each line marked and no tag a fence is made of, since the workspace fences the whole message
    itself and its screen holds one that carries a fence of its own as forged."""
    return "\n".join(f"| {line}" for line in nudge_fence.clean(text).splitlines())


def needs(root: Path, quote: Callable[[object], str] = _data) -> list[str]:
    """What waits for the lead: a job's agent asking, work to review and jobs sent back; one entry each, what a model or its work said
    given by ``quote``: fenced as data where it is printed, `_quoted` where it is sent as a message."""
    found = []
    for each in standing(root):
        name = str(each.entry.get("agent") or "")
        landing = backlog_ledger.landing(each.entry)
        if each.state == "running" and name and agent_job_record.state_of(name)[0] == "asking":
            found.append(f"{each.spec.id}: {name} asks its lead something (`poolhouse job follow {name}`); unanswered, it goes on or "
                         "reports when its wait is over")
        elif each.state == "accepted" and landing.get("state") == "failed":
            found.append(f"{each.spec.id}: pull request {landing.get('pr')} did not land: {landing.get('why')}. Correct it, then `poolhouse job "
                         f"backlog land {each.spec.id}` again, or `poolhouse job backlog retry {each.spec.id}`")
        elif each.state == "accepted" and not landing:
            found.append(f"{each.spec.id}: accepted; `poolhouse job backlog land {each.spec.id}` opens, reviews and merges its pull request")
        elif each.state == "review":
            found.append(f"{each.spec.id}: review branch {each.entry.get('branch')} at {each.entry.get('commit')}, read `poolhouse job result "
                         f"{name}`, then `poolhouse job grade {name} correct|partly|wrong --critique TEXT --check \"RUN => SAW\" [--land]`; "
                         "--land then opens, reviews and merges its pull request")
        elif each.state == "returned":
            found.append(f"{each.spec.id}: sent back. Split it, correct it, or `poolhouse job backlog retry {each.spec.id}`. Why:\n"
                         f"{quote(each.why)}")
    return found


def _peak(events: list[dict[str, Any]]) -> int:
    """The most tokens one step held: its prompt, read and reused, and what it wrote."""
    return max((sum(int(row.get(key) or 0) for key in ("input_tokens", "cache_read_tokens", "output_tokens"))
                for row in events if row.get("kind") == "usage"), default=0)


def _window(events: list[dict[str, Any]]) -> int:
    """The tokens the slot of the model held that the run was given, as its record says when it leased the model; 0 where it says none."""
    return max((int(row.get("window") or 0) for row in events if row.get("kind") == "model"), default=0)


def outcome(root: Path, host: Host, spec: backlog.Spec, name: str) -> dict[str, Any]:
    """What the ended run of agent ``name`` on ``job`` came to: the ledger fields of a job in `review`, or `returned` with why. Its commit
    has to stay within the job and the job's check has to pass on it, run here; what the run's record says of a check counts for nothing."""
    state, detail = agent_job_record.state_of(name)
    result, events = agent_job_record.result(name), agent_job_record.every(name)
    tree, rec = result.get("tree") or {}, agent_job_record.load(name)
    commit = str(tree.get("commit") or "")
    peak = _peak(events)   # a context that reached the window was compacted by the harness and the run went on: no size of it sends work back
    if state != "done":
        why = f"the run ended {state}: {agent_job_record.cleaned(result.get('error') or detail, 300)}"
        if rec is not None and (kept := agent_job_tree.recovered(rec)):   # a runner that is gone left its changes in the worktree
            why = f"{why}; {agent_job_record.cleaned(kept, 600)}"
    elif not commit or rec is None:
        why = "it changed nothing"
    else:
        why = (backlog_check.outside(root, spec, rec.commit, commit)
               or host.recheck(root, spec, commit, name, agent_job_record.folder(name) / "recheck.log"))
    return {"state": "returned" if why else "review", "why": why, "branch": tree.get("branch") or "", "commit": commit,
            "peak": peak, "window": _window(events), "tokens": {key: result.get(key, 0) for key in ("input_tokens", "output_tokens", "cache_read_tokens")}}


def _serving(host: Host, need: int = 0) -> tuple[str, str]:
    """``(model, base URL)`` of a live server of the job model whose slot holds ``need`` tokens (`backlog.room`); empty when there is none."""
    for port, entry in host.servers().items():
        window = int(entry.get("context") or 0) // max(1, int(entry.get("parallel") or 1))
        if not entry.get("embedding") and window >= need and model_matches(str(entry.get("model") or ""), host.model) and host.live(entry):
            return str(entry["model"]), f"http://127.0.0.1:{port}"
    return "", ""


def _mine(hold: Any) -> set[int]:
    """The processes of the runner's own ``hold``: its holder, by whose pid the broker's queue and claims name it."""
    return {int(hold.pid)} if hold is not None and hold.pid else set()


def _wanted_elsewhere(host: Host, hold: Any) -> str:
    """Who besides the runner wants the device now: a claim or a wait for one, a measurement, a request that waits, or any ask in the broker's
    queue but the runner's own (its holder's pid, or the broker lease it was granted), the job model in another shape too. Empty for nobody."""
    if host.measuring() is not None:
        return "a measurement holds the device"
    status = host.status()
    asks = [ask for ask in status.get("queue") or [] if ask.get("pid") not in _mine(hold) and not (hold.lease and ask.get("lease") == hold.lease)]
    return _others({**status, "queue": asks, "servers": []}, _mine(hold))


def _own_check(asking: dict[str, Any]) -> bool:
    """Whether ``asking`` (a holder, a waiting ask or a request) is Poolhouse's own canary check of a served model, which is nobody's use of it."""
    return bool(asking.get("check")) or str(asking.get("label") or "").startswith(CANARY)


def _checking(status: dict[str, Any]) -> bool:
    """Whether a canary check of Poolhouse's own holds, asks or waits for a model now."""
    asking = [*(status.get("queue") or []), *(one for server in status.get("servers") or [] for one in server.get("holders") or []),
              *(turn for turns in (status.get("requests") or {}).values() for turn in turns)]
    return any(map(_own_check, asking))


def _requests(status: dict[str, Any], mine: set[int], port: int | None) -> str:
    """Whose request, of a process not in ``mine``, waits in the node's request line or runs on the server at ``port``; empty for nobody's."""
    for device, turns in (status.get("requests") or {}).items():
        for turn in turns:
            if turn.get("pid") in mine or _own_check(turn):
                continue
            if not turn.get("running"):
                return f"a request waits for the {device}"
            if port and turn.get("port") == port:
                return f"port {port} is answering a request of pid {turn.get('pid')}"
    return ""


def _others(status: dict[str, Any], mine: set[int], port: int | None = None) -> str:
    """Who besides the processes ``mine`` holds a server, claims the device, waits for either or has a request on the server at ``port``; empty for
    nobody."""
    for name, claim in (status.get("claims") or {}).items():
        purpose = str((claim.get("info") or {}).get("purpose") or name)
        if purpose != "resident decision" and claim.get("pid") not in mine:
            return f"the device is claimed: {purpose}"
    for waiter in status.get("claim_waiters") or []:
        if waiter.get("pid") not in mine:
            return f"the device is waited for: {(waiter.get('info') or {}).get('purpose') or waiter.get('name')}"
    for ask in status.get("queue") or []:
        if ask.get("pid") not in mine and not _own_check(ask):   # whatever else waits wants the model, a `poolhouse serve up` of another one too
            return f"a model is waited for by {ask.get('label') or ask.get('pid')}"
    if why := _requests(status, mine, port):
        return why
    for server in status.get("servers") or []:
        if server.get("loading"):
            return "a model is loading"
        for holder in keeping(server):
            pid = holder.get("pid")
            if pid not in mine and pid != server.get("pid") and not str(holder.get("label") or "").startswith(UNUSING):
                return f"port {server.get('port')} is in use by {holder.get('label') or pid}"
    return ""


SERVE = "serve"
"""What `_not_free` gives as the model when none is served and nothing else is up: the runner may ask the broker for one."""


def _taken(host: Host, why: str) -> tuple[str, str]:
    """Not free, since ``why``: someone else has the model or the device, so the time it is left to them counts from now."""
    backlog_ledger.saw_others(host.clock())
    return why, ""


def _not_free(host: Host, need: int = 0) -> tuple[str, str]:
    """``(why the model is not free, the model to run on)``: one of the two is empty. The model is `SERVE` when no server is up at all and the
    runner holds no lease, so it may ask the broker for the job model."""
    if why := agent_job_queue.taken(host.model):
        return _taken(host, why)
    try:
        if host.measuring() is not None:
            return _taken(host, "a measurement holds the device")
        hold = host.hold()
        if hold is not None and hold.status != "ready":   # its own ask, queued or loading, is nobody else's use
            return f"the job model the runner asked for is {hold.status}", ""
        status = host.status()
        if why := _others(status, _mine(hold)):
            return _taken(host, why)
        model, url = _serving(host, need)
        if model and not host.takes(model):
            return f"the server of {model} is not one an agent takes as it stands, and the runner never starts another", ""
        if not model and not status.get("servers") and not any(map(host.live, host.servers().values())) and hold is None:
            return "", SERVE
        if not model:
            return (f"{host.model} is not being served with room for a job's session, and another server is up or the runner's own is coming; "
                    "the runner starts none beside it"), ""
        busy, waiting = host.busy(url), host.queued(url)
        if busy is False and not waiting:
            return "", model
        why = "the model is answering a request, or does not say"
        # A request nobody holds a lease for is somebody's, unless Poolhouse's own check held the model before or after it was seen.
        if (busy or waiting) and not (_checking(status) or _checking(host.status())):
            return _taken(host, why)
        return why, ""
    except UNAVAILABLE as why:
        return f"the model broker could not be asked: {why}", ""


def _agent_pid(name: str) -> int:
    """The process of the latest run of agent ``name``; 0 for none."""
    return agent_job_record.pid(name)


def _intruder(host: Host, name: str) -> str:
    """Why agent ``name`` must give the model up: a process outside its family holds a server, claims the device, waits for either or has a
    request on the job model's server; empty while none does. The server's own count of waiting requests stops nothing: the agent's second
    request and Poolhouse's canary wait there too."""
    mine = host.family(_agent_pid(name))
    try:
        if host.measuring() is not None:
            return "a measurement holds the device"
        if behind := [each.name for each in agent_job_queue.line(host.model) if each.waiting and each.name != name]:
            return f"{behind[0]} waits for the model's slot"
        return _others(host.status(), mine, urlsplit(_serving(host)[1]).port)
    except UNAVAILABLE:
        return ""


def _record(root: Path, ident: str, **fields: Any) -> None:
    def change(ledger: dict[str, Any]) -> None:
        ledger["jobs"][ident] = {**ledger["jobs"].get(ident, {}), **fields}

    backlog_ledger.edit(root, change)


def _given_up(root: Path, host: Host, each: Standing, why: str) -> tuple[str, str]:
    """Stop the agent of job ``each`` since ``why``. A run still ending when `stop` gives up on it keeps its job, and the next look asks
    again; the job is ready once the run has ended."""
    name = str(each.entry.get("agent"))
    backlog_ledger.saw_others(host.clock())   # before the stop: the runner, in this process or not, reads it as soon as the run has ended
    if host.start(["stop", name, "--why",f"stopped by the backlog runner, since {why}"]) == 1:
        _record(root, each.spec.id, yielding=why)
        return "running", f"{each.spec.id}: {name} is still ending, asked to stop since {why}"
    _record(root, each.spec.id, state="", why=f"it gave the model up: {why}", agent="", before=name, yielding="")
    return "waiting", f"{each.spec.id}: stopped {name}, since {why}; the job is ready again"


def _watched(root: Path, host: Host, each: Standing) -> tuple[str, str]:
    """One look at the running job ``each``: give the model up to someone else, or record what its ended run came to."""
    name = str(each.entry.get("agent"))
    state, asked = agent_job_record.state_of(name)[0], str(each.entry.get("yielding") or "")
    if state in agent_job_record.LIVE:
        if why := asked or _intruder(host, name):
            return _given_up(root, host, each, why)
        return "running", f"{each.spec.id}: running as {name}"
    if asked and state != "done":   # a run that finished before the stop took effect is settled like any other
        return _given_up(root, host, each, asked)
    now = spec_digest(root, each.spec)
    if now != each.entry.get("spec"):
        came: dict[str, Any] = {"state": "returned", "why": "its job changed while it ran",
                                "branch": str((agent_job_record.result(name).get("tree") or {}).get("branch") or "")}
    else:
        came = outcome(root, host, each.spec, name)
    _record(root, each.spec.id, **came, spec=now, yielding="")
    said = f"; why:\n{_data(came['why'])}" if came["why"] else f", branch {came['branch']}"
    return "settled", f"{each.spec.id}: {came['state']}{said}"


def watch(root: Path, host: Host) -> tuple[str, str] | None:
    """One look at the job of ``root`` that is running, by whoever asks (the runner, `backlog wait`, a grade), one at a time: an ended run is
    settled, and a live one gives the model up to anyone else. None when no job is running."""
    with lock.held(backlog_ledger.watching(root)), sessions.only_existing():
        for each in standing(root):
            if each.state == "running":
                return _watched(root, host, each)
    return None


def _held_for(root: Path, why: str) -> tuple[str, str]:
    """Hold the runner of ``root`` until a lead releases it again, so nothing is tried again every few seconds."""
    backlog_ledger.hold(root, why, time.time())
    return "held", f"held: {why}"


def _launch(root: Path, host: Host, each: Standing, model: str, lead: str) -> tuple[str, str]:
    """Start the agent of job ``each`` on ``model`` as a subagent of the runner's own session ``lead``, which outlives every other session."""
    released = str(backlog_ledger.read(root)["release"].get("lead"))
    spec = each.spec
    reasons = [str(one) for one in each.entry.get("reasons") or []]
    pinned = spec_digest(root, spec)
    task = backlog.brief(root, spec, lead, reasons)
    before = set(agent_job_record.names())
    earlier = str(each.entry.get("agent") or each.entry.get("before") or "")   # the run of this job before, which a stop by the runner left too
    went_on = bool(earlier) and (prior := agent_job_record.load(earlier)) is not None and agent_job_tree.continuable(prior)   # its branch holds work: go on from it
    words = ["start", "--task", task, "--edit", "--as", lead, "--kind", "backlog", "--spec", spec.id, "--model", model,
             *(["--continue", earlier] if went_on else []),
             *(["--memory", "--about", f"{spec.title} {' '.join(spec.write)}"] if spec.memory else [])]
    with contextlib.chdir(root):   # a start from the project's own folder works on that project, as a lead's does
        status = host.start(words)
    new = [name for name in agent_job_record.names() if name not in before and (rec := agent_job_record.load(name)) and rec.spec == spec.id]
    if status or not new:
        return _held_for(root, f"{spec.id}: no agent started under {lead}; a lead releases the runner again once what it said is settled")
    _record(root, spec.id, state="running", agent=new[-1], why="", spec=pinned, memory=spec.memory, landing={}, accepted_by="",
            attempts=int(each.entry.get("attempts") or 0) + 1)
    again = f", continuing the work of {earlier}" if went_on else ""
    return "launched", f"{spec.id}: started {new[-1]} under {lead}, released by {released}{again}"


def _posted(root: Path, host: Host, each: Standing) -> None:
    """Post job ``each`` to the board unless it is there, and keep what the board said of it with its entry, whatever becomes of its runs."""
    if not each.entry.get("posted"):
        _record(root, each.spec.id, posted=host.post(root, each.spec))


def _nothing_to_run(root: Path, host: Host) -> str:
    """Why the runner has no use for a server of its own now, empty while it has: it is held, or no job is ready to start."""
    if why := backlog.held(root, backlog_ledger.read(root)):
        return f"the runner is held: {why}"
    return "" if any(each.state == "ready" for each in standing(root)) else "no job is ready"


def _room(root: Path, next_up: Standing) -> int:
    """The tokens a server's slot must hold to be given the run of ``next_up`` (`backlog.room`)."""
    try:
        return backlog.room(backlog.estimate(root, next_up.spec))
    except (OSError, ValueError):
        return harnessing.MIN_WINDOW


def step(root: Path, host: Host) -> tuple[str, str]:
    """Do the next thing for the project at ``root`` and say what: ``running``, ``settled``, ``landed`` (a reviewed pull request moved),
    ``update`` (new code is installed and no job runs), ``serving`` (it asked the broker for the job model or gave its lease back),
    ``launched``, ``waiting`` for the model, ``held`` or ``idle`` (no job is ready). Nothing it does registers an ended session again."""
    if looked := watch(root, host):
        return looked
    if moved := host.land(root):
        return "landed", "\n".join(moved)
    if host.code() != host.started:
        return "update", f"new code is installed ({host.code()}); the runner starts again on it"
    with contextlib.suppress(*UNAVAILABLE):
        if (hold := host.hold()) and (why := _wanted_elsewhere(host, hold) or _nothing_to_run(root, host)):
            return "serving", f"{host.unserve()}, since {why}"
    if why := backlog.held(root, backlog_ledger.read(root)):
        return "held", f"held: {why}"
    ready = [each for each in standing(root) if each.state == "ready"]
    if not ready:
        return "idle", "no job is ready"
    try:
        for each in ready:
            _posted(root, host, each)
    except (OSError, ValueError, RuntimeError, Error) as err:
        return _held_for(root, f"{ready[0].spec.id} could not be posted to the board: {nudge_fence.clean(str(err))}; a lead releases the runner again")
    why, model = _not_free(host, _room(root, ready[0]))
    if why:
        return "waiting", f"waiting: {why}"
    seen = backlog_ledger.last_seen()
    if seen is not None and abs(host.clock() - seen) < host.idle_s:   # a clock set back holds the runner no longer than this either
        return "waiting", f"waiting: someone else had the model; a job starts once it has been left unused for {agent_job_record.span(host.idle_s)}"
    if model == SERVE:   # nothing is up and nobody else asks for the device: asked for at once, given back to whoever asks
        return "serving", host.serve()
    lead = host.session(backlog_ledger.read(root)["release"], root).name
    with sessions.only_existing():
        return _launch(root, host, ready[0], model, lead)


def pause(root: Path, host: Host) -> None:
    """Until the next look at the jobs of ``root``: `POLL_S`, or only until the running job's agent ends, so its end is seen at once."""
    entries = backlog_ledger.read(root)["jobs"].values()
    name = next((str(entry.get("agent")) for entry in entries if entry.get("state") == "running"), "")
    host.sleep(POLL_S, _agent_pid(name) if name else 0)


def run(root: Path, host: Host, say: Callable[[str], None], *, once: bool = False) -> int:
    """Work the jobs of ``root`` until stopped, or with ``once`` until one job has an outcome or none can start. One runner a device: a second
    one ends at once."""
    said, looks = "", 0
    try:
        with lock.only_one(backlog_ledger.folder() / "run.lock", wait=False, announce=say):
            while True:
                agent_job_tree.repush_all(say)   # a branch no network took at the end of its run goes to origin at a later look, in a thread
                try:
                    kind, text = step(root, host)
                except (Error, OSError, RuntimeError, ValueError) as why:   # a refused ask for the model too (`holding.Refusal`)
                    kind, text = "waiting", f"waiting: {type(why).__name__}: {why}"
                if text != said or looks % TELL_EVERY == 0:
                    if text != said:
                        say(text)
                    said = text
                    shown = listing(root)
                    if told := host.tell(root, backlog_keep.notices(shown, needs(root, _quoted))):
                        say(f"told {', '.join(told)} what waits for a lead")
                looks += 1
                if kind == "update":
                    break
                if once and kind in ("settled", "held", "idle"):
                    return 0
                if kind != "settled":   # a settled job leaves the model free: the next one starts now
                    pause(root, host)
    except lock.Busy as why:
        say(f"a backlog runner already runs on this device ({why})")
        return 1
    host.reexec()   # the lock is given up first, so the runner it becomes takes it again
    return 0
