"""The card runner: when the served model is free it takes the next ready card, runs it as a delegate on a branch of its own, and records what came
of it. One at a time on a device, and with no session open: nothing it does waits for a lead to be live.

It is held until a lead releases it, runs the cards that release recorded and those landed on the development branch since, by a pull request a lead
reviewed, and takes a paused tier only when the release names it. It runs a card only in a sandbox, as a subagent of its own session on the board
(`cards_keep.runner_session`), so a run outlives the lead that released it. It starts each from the project's own folder with the default reach,
which widens nothing. The next card starts as soon as the model is free; only after someone else was seen with it does the runner leave it to them
for `IDLE_S` more. Where no server is up at all and nobody else was seen, it asks the broker for the card model at once, and gives that lease back
to anyone else who asks and whenever no card is ready. Poolhouse's own canary check is nobody's use, and a delegate is stopped only for what names
somebody else: the server's count of waiting requests names nobody. An ended run waits for review only when its commit stays within the card and the
card's check passes on it, run again by this process (`cards_check`). It grades and reviews nothing: finished work waits for a lead, whose grade
accepts or rejects it (`cards_ledger.graded`) and whose review lands it (`cards_land.propose`); the runner then merges it once its checks pass
(`cards_land.advance`). Between cards it runs again on new code, and it tells each live lead what waits for one (`cards_keep.Teller`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil

from poolhouse import (
    cards,
    cards_check,
    cards_keep,
    cards_land,
    cards_ledger,
    delegate_confined,
    delegate_record,
    delegate_store as store,
    devbranch,
    harnessing,
    jobs,
    lock,
)
from poolhouse.board import session as sessions
from poolhouse.board.client import NodeError
from poolhouse.client import counters
from poolhouse.errors import Denied
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission, broker_wire
from poolhouse.serve.broker import BrokerError
from poolhouse.serve.manager import measurement_on_the_card
from poolhouse.serve.matching import model_matches
from poolhouse.serve.reclaim import busy_now
from poolhouse.workspace import nudge_fence

__all__ = ["IDLE_S", "Host", "Standing", "broker_status", "card_digest", "digest", "family", "held", "landed_as", "listing", "needs", "outcome",
           "pause", "queued", "rest", "run", "standing", "stated", "step", "tier_number", "watch"]

IDLE_S = 60.0
"""The seconds a model someone else was seen using is left to them before a card starts: a minute covers the gap between one client's calls, so a
card is not started only to be stopped and its work lost. A model nobody else was seen with is taken at once."""
POLL_S = 10.0
TELL_EVERY = 30
"""Looks between tellings of what waits for a lead when nothing has changed, so a lead that comes later is told too."""
OVERSIZE = cards.COMPACTS_AT * 9 // 10
"""A run whose context came this near the compaction point did not fit its session."""
CANARY = "sentinel-canary"
"""The label of the broker's lease for its canary check of a served model."""
UNUSING = ("poolhouse-serve up ", CANARY)
"""How a holder that is nobody's use of the model is labelled: a `poolhouse-serve up` that waits on its server asks it nothing, and the broker's
canary check is Poolhouse's own. A server left up holds itself (its holder's process is the server's), which is no use either."""
DEFERRED = "llamacpp:requests_deferred"
UNAVAILABLE = (BrokerError, OSError, RuntimeError, ValueError)
CARD_MODEL = "Qwen3.8-Flash-Next"
"""The model cards are written for: any quant of it a server holds."""


def queued(base_url: str) -> int:
    """The requests waiting for a slot on the server at ``base_url``; 0 where it does not say."""
    for line in counters.metrics_text(base_url).splitlines():
        name, _, value = line.partition(" ")
        if name == DEFERRED:
            return int(float(value)) if value.replace(".", "", 1).isdigit() else 0
    return 0


def family(pid: int) -> set[int]:
    """``pid`` and every process below it: a delegate's runner, and on Windows the interpreter a virtual environment's launcher starts under it,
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


@dataclass(slots=True)
class Host:
    """What the runner asks of this computer, and how it starts and stops a delegate (`poolhouse-delegate`'s own command line)."""

    start: Callable[[list[str]], int]
    status: Callable[[], dict[str, Any]] = broker_status
    servers: Callable[[], dict[int, dict[str, Any]]] = recorded_servers
    live: Callable[[dict[str, Any]], bool] = admission.live
    measuring: Callable[[], Any] = measurement_on_the_card
    busy: Callable[[str], bool | None] = busy_now
    queued: Callable[[str], int] = queued
    takes: Callable[[str], bool] = harnessing.takes_up
    sandbox: Callable[[], str] = delegate_confined.unsandboxable
    family: Callable[[int], set[int]] = family
    recheck: Callable[[Path, cards.Card, str, str, Path], str] = cards_check.rerun
    session: Callable[[dict[str, Any], Path], Any] = dataclasses.field(default=None)   # type: ignore[assignment]
    """The runner's own session on the board of a release (`cards_keep.runner_session`), which its delegates are started under."""
    code: Callable[[], str] = cards_keep.code
    started: str = ""
    """What `code` said when this runner started; a runner whose code has changed since runs again (`reexec`) between cards."""
    reexec: Callable[[], None] = cards_keep.reexec
    serve: Callable[[], str] = cards_keep.serve
    unserve: Callable[[], str] = cards_keep.unserve
    hold: Callable[[], Any] = cards_keep.own_hold
    """The runner's own hold on the card model's server (`cards_keep.serve`, a `holding.Hold`); None for none."""
    remember: Callable[[dict[str, Any]], object] = cards_keep.served_shape
    land: Callable[[Path], list[str]] = cards_land.advance
    tell: Callable[[Path, dict[str, str]], list[str]] = dataclasses.field(default=None)   # type: ignore[assignment]
    """Tells each live lead, once, what waits for one (`cards_keep.Teller`)."""
    clock: Callable[[], float] = time.time
    """The time of day, which every process of the computer shares: what one sees of the model is timed for all (`cards_ledger.saw_others`)."""
    sleep: Callable[[float, int], None] = rest
    model: str = CARD_MODEL
    idle_s: float = IDLE_S

    def __post_init__(self) -> None:
        if self.session is None:
            held: dict[str, Any] = {}
            self.session = lambda release, root: cards_keep.runner_session(release, root, held)
        if self.tell is None:
            tellers: dict[Path, cards_keep.Teller] = {}

            def tell(root: Path, news: dict[str, str]) -> list[str]:
                release = cards_ledger.read(root)["release"]
                if not release:
                    return []
                teller = tellers.setdefault(root, cards_keep.Teller(lambda: self.session(release, root)))
                return teller.tell(news)

            self.tell = tell
        self.started = self.started or self.code()


@dataclass(frozen=True, slots=True)
class Standing:
    """Where one card stands: its state, why, and its entry in the ledger."""

    card: cards.Card
    state: str
    why: str
    entry: dict[str, Any]
    row: cards.Row | None


def digest(text: str) -> str:
    """The short digest by which a card's file and a stated reason to hold are told apart."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def stated(root: Path) -> str:
    """The reason the project itself states for holding the runner; empty for none."""
    path = root / cards.HOLD
    return " ".join(path.read_text(encoding="utf-8").split()) if path.is_file() else ""


def held(root: Path, ledger: dict[str, Any]) -> str:
    """Why no card is started in the project at ``root``; empty once a lead has released it. A new reason stated by the project holds it again."""
    if ledger["hold"]:
        return ledger["hold"]
    release = ledger["release"]
    if release and release.get("hold") == digest(stated(root)):
        return ""
    return stated(root) or "no lead has released the runner: `poolhouse-delegate cards release --why TEXT`"


def tier_number(row: cards.Row) -> str:
    """The number a tier's heading starts with, which a release names it by; empty for a heading with none."""
    head = row.tier.split(".", 1)[0]
    return head if head.isdigit() else ""


def card_digest(root: Path, card: cards.Card) -> str:
    return digest((root / cards.FOLDER / f"{card.id}.toml").read_text(encoding="utf-8"))


def landed_as(root: Path, card: cards.Card) -> str:
    """The digest of ``card``'s file as the development branch on origin holds it: a change that lands there came by a pull request a lead
    reviewed, so a release covers it as it covers the cards it recorded. Empty where git holds no such file."""
    branch = devbranch.development_branch(root)
    try:
        done = subprocess.run(["git", "-C", str(root), "show", f"refs/remotes/origin/{branch}:{cards.FOLDER}/{card.id}.toml"],
                              capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return digest(done.stdout) if done.returncode == 0 else ""


def _state(root: Path, card: cards.Card, entry: dict[str, Any], found: tuple[cards.Row | None, list[str], set[str], dict[str, Any]],
           ) -> tuple[str, str]:
    row, wrong, ids, release = found
    state = str(entry.get("state") or "")
    if state in ("running", "review", "accepted"):
        return state, str(entry.get("why") or "")
    if wrong or row is None:
        return "invalid", "; ".join(wrong)
    now = card_digest(root, card)
    if release and release.get("cards", {}).get(card.id) != now and landed_as(root, card) != now:
        return "unreleased", ("added or changed since the release and not landed on the development branch as it stands; a reviewed pull request "
                              "or `poolhouse-delegate cards release` releases it")
    if state == "returned" and entry.get("card") == now:
        return state, str(entry.get("why") or "")
    if row.paused and tier_number(row) not in release.get("tiers", ()):
        return "paused", f"its tier is paused: {row.tier}"
    if waiting := [each for each in card.after if each in ids]:
        return "waiting", f"after {', '.join(waiting)}"
    return "ready", ""


def standing(root: Path) -> list[Standing]:
    """Every card of the project at ``root`` in backlog order, with where it stands."""
    wrong, ledger, rows = cards.problems(root), cards_ledger.read(root), cards.backlog(root)
    found = cards.ordered(root)
    ids = {card.id for card in found}
    out = []
    for card in found:
        entry = ledger["cards"].get(card.id) or {}
        row = cards.row_of(card, rows)
        state, why = _state(root, card, entry, (row, wrong.get(card.id, []), ids, ledger["release"]))
        out.append(Standing(card, state, why, entry, row))
    return out


def listing(root: Path) -> dict[str, Any]:
    """The cards of ``root`` as the commands and the web page show them, kept for the page as it is made. What was kept of accepted work whose card
    has landed (its file is gone) is dropped."""
    cards_ledger.landed(root, {card.id for card in cards.load(root)[0]})
    ledger, rows = cards_ledger.read(root), []
    for each in standing(root):
        try:
            tokens = cards.estimate(root, each.card).total
        except (OSError, ValueError):
            tokens = 0
        rows.append({"id": each.card.id, "title": each.card.title, "state": each.state, "why": each.why,
                     "tier": each.row.tier if each.row else "", "row": each.card.row, "budget": tokens,
                     **{key: each.entry.get(key) for key in ("delegate", "branch", "commit", "peak", "tokens", "memory", "attempts")}})
    broken = [{"id": ident, "title": "", "state": "invalid", "why": "; ".join(why)} for ident, why in cards.problems(root).items()
              if ident not in {row["id"] for row in rows}]
    shown = {"project": str(root), "at": time.time(), "held": held(root, ledger), "release": ledger["release"], "cards": [*rows, *broken]}
    cards_ledger.publish(shown)
    return shown


def _data(text: object) -> str:
    """``text``, which may hold a local model's words or what its work printed, fenced as data."""
    return nudge_fence.fenced([nudge_fence.clean(text)])


def needs(root: Path) -> list[str]:
    """What waits for the lead: a card's delegate asking, work to review and cards sent back; one entry each, what a model or its work said
    fenced as data."""
    found = []
    for each in standing(root):
        name = str(each.entry.get("delegate") or "")
        landing = each.entry.get("landing") or {}
        if each.state == "running" and name and delegate_record.state_of(name)[0] == "asking":
            found.append(f"{each.card.id}: {name} asks its lead something (`poolhouse-delegate follow {name}`); unanswered, it goes on or "
                         "reports when its wait is over")
        elif each.state == "accepted" and landing.get("state") == "failed":
            found.append(f"{each.card.id}: pull request {landing.get('pr')} did not land: {landing.get('why')}. Correct it, then `poolhouse-delegate "
                         f"cards land {each.card.id}` again, or `poolhouse-delegate cards retry {each.card.id}`")
        elif each.state == "accepted" and not landing:
            found.append(f"{each.card.id}: accepted; `poolhouse-delegate cards land {each.card.id}` opens, reviews and merges its pull request")
        elif each.state == "review":
            found.append(f"{each.card.id}: review branch {each.entry.get('branch')} at {each.entry.get('commit')}, read `poolhouse-delegate result "
                         f"{name}`, then `poolhouse-delegate grade {name} correct|partly|wrong --critique TEXT --check \"RUN => SAW\" [--land]`; "
                         "--land then opens, reviews and merges its pull request")
        elif each.state == "returned":
            found.append(f"{each.card.id}: sent back. Split it, correct it, or `poolhouse-delegate cards retry {each.card.id}`. Why:\n"
                         f"{_data(each.why)}")
    return found


def _peak(events: list[dict[str, Any]]) -> int:
    """The most tokens one step held: its prompt, read and reused, and what it wrote."""
    return max((sum(int(row.get(key) or 0) for key in ("input_tokens", "cache_read_tokens", "output_tokens"))
                for row in events if row.get("kind") == "usage"), default=0)


def outcome(root: Path, host: Host, card: cards.Card, name: str) -> dict[str, Any]:
    """What the ended run of delegate ``name`` on ``card`` came to: the ledger fields of a card in `review`, or `returned` with why. Its commit
    has to stay within the card and the card's check has to pass on it, run here; what the run's record says of a check counts for nothing."""
    state, detail = delegate_record.state_of(name)
    result, events = store.result(name), delegate_record.every(name)
    tree, rec = result.get("tree") or {}, store.load(name)
    commit = str(tree.get("commit") or "")
    peak = _peak(events)
    if peak >= OVERSIZE:
        why = f"oversize: its context reached {peak:,} tokens, so split the card"
    elif state != "done":
        why = f"the run ended {state}: {delegate_record.cleaned(result.get('error') or detail, 300)}"
    elif not commit or rec is None:
        why = "it changed nothing"
    else:
        why = (cards_check.outside(root, card, rec.commit, commit)
               or host.recheck(root, card, commit, name, store.folder(name) / "recheck.log"))
    return {"state": "returned" if why else "review", "why": why, "branch": tree.get("branch") or "", "commit": commit,
            "peak": peak, "tokens": {key: result.get(key, 0) for key in ("input_tokens", "output_tokens", "cache_read_tokens")}}


def _serving(host: Host) -> tuple[str, str]:
    """``(model, base URL)`` of a live server of the card model whose slot holds a card's session, whose shape is kept for when the runner asks
    for one itself; empty when there is none."""
    for port, entry in host.servers().items():
        window = int(entry.get("context") or 0) // max(1, int(entry.get("parallel") or 1))
        if not entry.get("embedding") and window >= cards.CAP * 2 and model_matches(str(entry.get("model") or ""), host.model) and host.live(entry):
            host.remember(entry)
            return str(entry["model"]), f"http://127.0.0.1:{port}"
    return "", ""


def _mine(hold: Any) -> set[int]:
    """The processes of the runner's own ``hold``: its holder, by whose pid the broker's queue and claims name it."""
    return {int(hold.pid)} if hold is not None and hold.pid else set()


def _wanted_elsewhere(host: Host, hold: Any) -> str:
    """Who besides the runner wants the device now: a claim or a wait for one, a measurement, a request that waits, or any ask in the broker's
    queue but the runner's own (its holder's pid, or the broker lease it was granted), the card model in another shape too. Empty for nobody."""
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
        if ask.get("pid") not in mine and not _own_check(ask):   # whatever else waits wants the model, a `poolhouse-serve up` of another one too
            return f"a model is waited for by {ask.get('label') or ask.get('pid')}"
    if why := _requests(status, mine, port):
        return why
    for server in status.get("servers") or []:
        if server.get("loading"):
            return "a model is loading"
        for holder in server.get("holders") or []:
            pid = holder.get("pid")
            if pid not in mine and pid != server.get("pid") and not str(holder.get("label") or "").startswith(UNUSING):
                return f"port {server.get('port')} is in use by {holder.get('label') or pid}"
    return ""


SERVE = "serve"
"""What `_not_free` gives as the model when none is served and nothing else is up: the runner may ask the broker for one."""


def _taken(host: Host, why: str) -> tuple[str, str]:
    """Not free, since ``why``: someone else has the model or the device, so the time it is left to them counts from now."""
    cards_ledger.saw_others(host.clock())
    return why, ""


def _not_free(host: Host) -> tuple[str, str]:
    """``(why the model is not free, the model to run on)``: one of the two is empty. The model is `SERVE` when no server is up at all and the
    runner holds no lease, so it may ask the broker for the card model."""
    if live := [name for name in store.names() if delegate_record.state_of(name)[0] in delegate_record.LIVE]:
        return _taken(host, f"{live[0]} is running; one delegate at a time")
    try:
        if host.measuring() is not None:
            return _taken(host, "a measurement holds the device")
        hold = host.hold()
        if hold is not None and hold.status != "ready":   # its own ask, queued or loading, is nobody else's use
            return f"the card model the runner asked for is {hold.status}", ""
        status = host.status()
        if why := _others(status, _mine(hold)):
            return _taken(host, why)
        model, url = _serving(host)
        if model and not host.takes(model):
            return f"the server of {model} is not one a delegate takes as it stands, and the runner never starts another", ""
        if not model and not status.get("servers") and not host.servers() and hold is None:
            return "", SERVE
        if not model:
            return (f"{host.model} is not being served with room for a card's session, and another server is up or the runner's own is coming; "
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


def _delegate_pid(name: str) -> int:
    """The process recorded as running delegate ``name``; 0 for none."""
    return int(jobs.recorded(delegate_record.JOB, home=delegate_record.folder(name)).get("pid") or 0)


def _intruder(host: Host, name: str) -> str:
    """Why delegate ``name`` must give the model up: a process outside its family holds a server, claims the device, waits for either or has a
    request on the card model's server; empty while none does. The server's own count of waiting requests stops nothing: the delegate's second
    request and Poolhouse's canary wait there too."""
    mine = host.family(_delegate_pid(name))
    try:
        if host.measuring() is not None:
            return "a measurement holds the device"
        return _others(host.status(), mine, urlsplit(_serving(host)[1]).port)
    except UNAVAILABLE:
        return ""


def _record(root: Path, ident: str, **fields: Any) -> None:
    def change(ledger: dict[str, Any]) -> None:
        ledger["cards"][ident] = {**ledger["cards"].get(ident, {}), **fields}

    cards_ledger.edit(root, change)


def _given_up(root: Path, host: Host, each: Standing, why: str) -> tuple[str, str]:
    """Stop the delegate of card ``each`` since ``why``. A run still ending when `stop` gives up on it keeps its card, and the next look asks
    again; the card is ready once the run has ended."""
    name = str(each.entry.get("delegate"))
    cards_ledger.saw_others(host.clock())   # before the stop: the runner, in this process or not, reads it as soon as the run has ended
    if host.start(["stop", name, "--why",f"stopped by the card runner, since {why}"]) == 1:
        _record(root, each.card.id, yielding=why)
        return "running", f"{each.card.id}: {name} is still ending, asked to stop since {why}"
    _record(root, each.card.id, state="", why=f"it gave the model up: {why}", delegate="", yielding="")
    return "waiting", f"{each.card.id}: stopped {name}, since {why}; the card is ready again"


def _watched(root: Path, host: Host, each: Standing) -> tuple[str, str]:
    """One look at the running card ``each``: give the model up to someone else, or record what its ended run came to."""
    name = str(each.entry.get("delegate"))
    state, asked = delegate_record.state_of(name)[0], str(each.entry.get("yielding") or "")
    if state in delegate_record.LIVE:
        if why := asked or _intruder(host, name):
            return _given_up(root, host, each, why)
        return "running", f"{each.card.id}: running as {name}"
    if asked and state != "done":   # a run that finished before the stop took effect is settled like any other
        return _given_up(root, host, each, asked)
    now = card_digest(root, each.card)
    if now != each.entry.get("card"):
        came: dict[str, Any] = {"state": "returned", "why": "its card changed while it ran",
                                "branch": str((store.result(name).get("tree") or {}).get("branch") or "")}
    else:
        came = outcome(root, host, each.card, name)
    _record(root, each.card.id, **came, card=now, yielding="")
    said = f"; why:\n{_data(came['why'])}" if came["why"] else f", branch {came['branch']}"
    return "settled", f"{each.card.id}: {came['state']}{said}"


def watch(root: Path, host: Host) -> tuple[str, str] | None:
    """One look at the card of ``root`` that is running, by whoever asks (the runner, `cards wait`, a grade), one at a time: an ended run is
    settled, and a live one gives the model up to anyone else. None when no card is running."""
    with lock.held(cards_ledger.watching(root)), sessions.only_existing():
        for each in standing(root):
            if each.state == "running":
                return _watched(root, host, each)
    return None


def _held_for(root: Path, why: str) -> tuple[str, str]:
    """Hold the runner of ``root`` until a lead releases it again, so nothing is tried again every few seconds."""
    cards_ledger.edit(root, lambda ledger: ledger.update(hold=why))
    return "held", f"held: {why}"


def _launch(root: Path, host: Host, each: Standing, model: str, lead: str) -> tuple[str, str]:
    """Start the delegate of card ``each`` on ``model`` as a subagent of the runner's own session ``lead``, which outlives every other session."""
    released = str(cards_ledger.read(root)["release"].get("lead"))
    card = each.card
    reasons = [str(one) for one in each.entry.get("reasons") or []]
    pinned = card_digest(root, card)
    task = cards.brief(root, card, lead, reasons)
    before = set(store.names())
    words = ["start", "--task", task, "--edit", "--as", lead, "--kind", "card", "--card", card.id, "--model", model,
             *(["--memory", "--about", f"{card.title} {' '.join(card.write)}"] if card.memory else [])]
    # No `--project`: naming one is a widening argument, which the launch gate refuses a marked process the node places in no session, as a
    # detached runner is. A start from the project's own folder has the default reach, in a registered project only (design-isolated-launcher 8.3).
    with contextlib.chdir(root):
        status = host.start(words)
    new = [name for name in store.names() if name not in before and (rec := store.load(name)) and rec.card == card.id]
    if status or not new:
        return _held_for(root, f"{card.id}: no delegate started under {lead}; a lead releases the runner again once what it said is settled")
    _record(root, card.id, state="running", delegate=new[-1], why="", card=pinned, memory=card.memory,
            attempts=int(each.entry.get("attempts") or 0) + 1)
    return "launched", f"{card.id}: started {new[-1]} under {lead}, released by {released}"


def _nothing_to_run(root: Path, host: Host) -> str:
    """Why the runner has no use for a server of its own now, empty while it has: it is held, or no card is ready to start."""
    if why := held(root, cards_ledger.read(root)) or host.sandbox():
        return f"the runner is held: {why}"
    return "" if any(each.state == "ready" for each in standing(root)) else "no card is ready"


def step(root: Path, host: Host) -> tuple[str, str]:
    """Do the next thing for the project at ``root`` and say what: ``running``, ``settled``, ``landed`` (a reviewed pull request moved),
    ``update`` (new code is installed and no card runs), ``serving`` (it asked the broker for the card model or gave its lease back),
    ``launched``, ``waiting`` for the model, ``held`` or ``idle`` (no card is ready). Nothing it does registers an ended session again."""
    if looked := watch(root, host):
        return looked
    if moved := host.land(root):
        return "landed", "\n".join(moved)
    if host.code() != host.started:
        return "update", f"new code is installed ({host.code()}); the runner starts again on it"
    with contextlib.suppress(*UNAVAILABLE):
        if (hold := host.hold()) and (why := _wanted_elsewhere(host, hold) or _nothing_to_run(root, host)):
            return "serving", f"{host.unserve()}, since {why}"
    if why := held(root, cards_ledger.read(root)):
        return "held", f"held: {why}"
    if why := host.sandbox():
        return "held", f"held: a card runs only in a sandbox: {why}"
    ready = [each for each in standing(root) if each.state == "ready"]
    if not ready:
        return "idle", "no card is ready"
    why, model = _not_free(host)
    if why:
        return "waiting", f"waiting: {why}"
    seen = cards_ledger.last_seen()
    if seen is not None and abs(host.clock() - seen) < host.idle_s:   # a clock set back holds the runner no longer than this either
        return "waiting", f"waiting: someone else had the model; a card starts once it has been left unused for {delegate_record.span(host.idle_s)}"
    if model == SERVE:   # nothing is up and nobody else asks for the device: asked for at once, given back to whoever asks
        return "serving", host.serve()
    lead = host.session(cards_ledger.read(root)["release"], root).name
    with sessions.only_existing():
        return _launch(root, host, ready[0], model, lead)


def pause(root: Path, host: Host) -> None:
    """Until the next look at the cards of ``root``: `POLL_S`, or only until the running card's delegate ends, so its end is seen at once."""
    entries = cards_ledger.read(root)["cards"].values()
    name = next((str(entry.get("delegate")) for entry in entries if entry.get("state") == "running"), "")
    host.sleep(POLL_S, _delegate_pid(name) if name else 0)


def run(root: Path, host: Host, say: Callable[[str], None], *, once: bool = False) -> int:
    """Work the cards of ``root`` until stopped, or with ``once`` until one card has an outcome or none can start. One runner a device: a second
    one ends at once."""
    said, looks = "", 0
    try:
        with lock.only_one(cards_ledger.folder() / "run.lock", wait=False, announce=say):
            while True:
                try:
                    kind, text = step(root, host)
                except (Denied, NodeError, OSError, RuntimeError, ValueError) as why:
                    kind, text = "waiting", f"waiting: {type(why).__name__}: {why}"
                if text != said or looks % TELL_EVERY == 0:
                    if text != said:
                        say(text)
                    said = text
                    shown = listing(root)
                    if told := host.tell(root, cards_keep.notices(shown, needs(root))):
                        say(f"told {', '.join(told)} what waits for a lead")
                looks += 1
                if kind == "update":
                    break
                if once and kind in ("settled", "held", "idle"):
                    return 0
                if kind != "settled":   # a settled card leaves the model free: the next one starts now
                    pause(root, host)
    except lock.Busy as why:
        say(f"a card runner already runs on this device ({why})")
        return 1
    host.reexec()   # the lock is given up first, so the runner it becomes takes it again
    return 0
