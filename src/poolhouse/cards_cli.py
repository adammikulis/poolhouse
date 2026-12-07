"""``poolhouse-agent cards ACTION``: the session cards of the project's backlog, and the runner that works them (`poolhouse.cards_run`).

    list     check     show ID     next     split ID
    release --why TEXT [--tier N ...]     hold --why TEXT     retry ID     run [--once | --detach]     wait     land ID [--once]
    answer ID --why TEXT

`release`, `hold`, `retry`, `run`, `wait`, `land` and `answer` are a lead's: an agent, and whatever it starts, is refused. A release records each card as it
stands; one added or changed since runs once it lands on the development branch by a reviewed pull request, or at the next release. `land` does
everything after a lead's accepting grade (`poolhouse.cards_land`), for that lead; `hold` stops a landing too.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import time
from collections.abc import Callable
from pathlib import Path

from poolhouse import (
    agent_task_store as store,
    authority,
    caller,
    cards,
    cards_keep,
    cards_land,
    cards_ledger,
    cards_run,
    harnessid,
    isolation,
    jobs,
    node_launch,
)
from poolhouse.board import place, session as sessions
from poolhouse.board.client import Client
from poolhouse.command import flag, option
from poolhouse.errors import Denied
from poolhouse.log import say
from poolhouse.workspace import nudge_fence

__all__ = ["ACTIONS", "OPTIONS", "command", "project_of"]

ACTIONS = ("list", "check", "show", "next", "split", "release", "hold", "retry", "run", "wait", "land", "answer")
OPTIONS = (
    flag("action", choices=ACTIONS), flag("card", nargs="?", default="", metavar="ID"),
    flag("--project", default="", metavar="DIR", help="the project whose cards these are (default: the one this command runs in)"),
    flag("--why", default="", help="release and hold: the reason, kept with the record; answer: the answer"),
    flag("--tier", action="append", default=[], metavar="N", help="release: a paused tier of the backlog the runner may work, by its number"),
    flag("--as", dest="parent", default="", metavar="AGENT", help="release: the session that is the cards' lead (default: this command's)"),
    flag("--once", action="store_true", help="run: end when one card has an outcome, or none can start; land: return once the review is "
                                              "recorded, and the runner merges it"),
    flag("--detach", action="store_true", help="run: go on in a process of its own, with its output in a log"),
    flag("--idle-minutes", type=float, default=cards_run.IDLE_S / 60,
         help="run: how long a model someone else used is left to them before a card starts (default: %(default)g)"),
    option("json", help="list: print the listing as JSON"))
JOB = "runner"
LAND_WAIT_S = 45 * 60.0
"""How long `land` waits in the foreground for the checks and the merge; the runner carries on after it."""


def project_of(given: str) -> Path:
    """The project at ``given``, or the one holding this folder: the nearest folder up with a backlog; ValueError for none."""
    here = Path(given or ".").resolve()
    found = next((each for each in (here, *here.parents) if (each / "HANDOFF.md").is_file()), None)
    if found is None:
        raise ValueError(f"{here} is in no project with a HANDOFF.md backlog")
    return found


def _leads(action: str) -> None:
    isolation.require_attended(action)
    authority.require("workspace.agents", action)


def _line(row: dict) -> str:
    run = f"  {row['delegate']}" if row.get("delegate") else ""
    peak = f"  peak {row['peak']:,}" if row.get("peak") else ""
    why = f"  {row['why']}" if row.get("why") else ""
    return f"{row['state']:<9} {row['id']}  {row['budget']:,} tokens  {row['title']}{run}{peak}{why}"


def _list(root: Path, args: argparse.Namespace) -> int:
    shown = cards_run.listing(root)
    if args.json:
        say(json.dumps(shown, indent=1))
        return 0
    release = shown["release"]
    tiers = f", paused tier(s) {', '.join(release['tiers'])} included" if release.get("tiers") else ""
    say(f"held: {shown['held']}" if shown["held"] else f"released for lead {release.get('lead')}{tiers}")
    say(nudge_fence.fenced([nudge_fence.clean(_line(row)) for row in shown["cards"]]) if shown["cards"] else "no card")
    for line in cards_run.needs(root):
        say(f"waits for the lead: {line}")
    return 0


def _check(root: Path, _args: argparse.Namespace) -> int:
    wrong = cards.problems(root)
    for ident, why in sorted(wrong.items()):
        for each in why:
            say(f"{ident}: {each}")
    for card in cards.ordered(root):
        if card.id not in wrong:
            say(f"{card.id}: good, {cards.estimate(root, card).said()}")
    say(f"{len(wrong)} with problems" if wrong else "every card is good")
    return 1 if wrong else 0


def _known(root: Path, ident: str) -> cards_run.Standing:
    found = next((each for each in cards_run.standing(root) if each.card.id == ident), None)
    if found is None:
        raise ValueError(f"no card {ident!r}; `poolhouse-agent cards list` lists them")
    return found


def _show(root: Path, args: argparse.Namespace) -> int:
    each = _known(root, args.card)
    say(f"{each.card.id}: {each.state}")
    if each.why:
        say(nudge_fence.fenced([nudge_fence.clean(each.why)]))
    say(f"row: {each.row.tier} / {each.row.item}" if each.row else f"row: none begins {each.card.row!r}")
    say(f"budget: {cards.estimate(root, each.card).said()} (most {cards.most(cards_keep.window()):,}; the harness compacts at {cards.compacts_at(cards_keep.window()):,} of the {cards_keep.window():,} the card model is served in)")
    lead = str(cards_ledger.read(root)["release"].get("lead") or "the lead that releases the runner")
    say(cards.brief(root, each.card, lead, [str(one) for one in each.entry.get("reasons") or []]))
    return 0


def _next(root: Path, _args: argparse.Namespace) -> int:
    ready = next((each for each in cards_run.standing(root) if each.state == "ready"), None)
    why = cards.held(root, cards_ledger.read(root))
    say(f"{ready.card.id}: {ready.card.title}" if ready else "no card is ready")
    if why:
        say(f"held: {why}")
    return 0 if ready and not why else 1


def _split(root: Path, args: argparse.Namespace) -> int:
    made = cards.split(root, _known(root, args.card).card.id)
    say(f"split {args.card} into {', '.join(made)}: narrow each one's task, read and write, run `cards check`, and publish the change")
    return 0


def _reason(args: argparse.Namespace) -> str:
    if not args.why.strip():
        raise ValueError(f"{args.action} says why: --why TEXT")
    return " ".join(args.why.split())


def _release(root: Path, args: argparse.Namespace) -> int:
    _leads("releasing the card runner")
    why = _reason(args)
    numbers = {cards_run.tier_number(row) for row in cards.backlog(root) if row.paused} - {""}
    if unknown := [each for each in args.tier if each not in numbers]:
        raise ValueError(f"no paused tier {', '.join(unknown)}; the paused ones are {', '.join(sorted(numbers)) or 'none'}")
    client = Client(node_launch.default_state())
    board = place.at_path(client, root)
    lead = harnessid.launcher(client, board, args.parent).name
    if store.load(lead) is not None:
        raise ValueError(f"{lead} is an agent, which leads no card")
    release = {"lead": lead, "board": board, "why": why, "tiers": sorted(set(args.tier)), "at": time.time(),
               "hold": cards.digest(cards.stated(root)),
               "cards": {card.id: cards_run.card_digest(root, card) for card in cards.load(root)[0]}}
    cards_ledger.edit(root, lambda ledger: ledger.update(release=release, hold=""))
    caller.record("cards.release", lead=lead, project=str(root), why=why, tiers=release["tiers"])
    say(f"released: ready cards run as agents of {lead}" + (f", paused tier(s) {', '.join(release['tiers'])} included" if args.tier else ""))
    say("`poolhouse-agent cards run --detach` starts the runner, which needs no session after this; the device's Poolhouse host starts it "
        "again after a restart. Any live lead is told what waits for one")
    for line in cards_run.needs(root):
        say(f"waits for you: {line}")
    cards_run.listing(root)
    return 0


def _hold(root: Path, args: argparse.Namespace) -> int:
    _leads("holding the card runner")
    why = _reason(args)
    cards_ledger.hold(root, why, time.time())
    caller.record("cards.hold", project=str(root), why=why)
    say("held: no further card starts and nothing lands; an agent that is running goes on (`poolhouse-agent stop NAME` ends it)")
    cards_run.listing(root)
    return 0


def _retry(root: Path, args: argparse.Namespace) -> int:
    _leads("returning a card to the queue")
    each = _known(root, args.card)
    if each.state == "running":
        raise ValueError(f"{args.card} is running; `poolhouse-agent stop {each.entry.get('delegate')}` ends it")

    def requeue(ledger: dict) -> dict:
        entry = ledger["cards"].setdefault(args.card, {})
        proposed = cards_ledger.landing(entry)
        entry.update(state="", why="", landing={}, accepted_by="")
        return proposed

    proposed = cards_ledger.edit(root, requeue)
    cards_run.listing(root)
    say(f"{args.card} is in the queue again")
    if proposed.get("state") in ("checks", "failed"):
        say(f"nothing here merges pull request {proposed['pr']} now: close it")
    return 0


def land(root: Path, ident: str, *, once: bool = False, sleep: Callable[[float], None] = time.sleep, call: cards_land.Run = cards_land.run) -> int:
    """Land card ``ident``'s accepted work (`cards_land.propose`), then wait up to `LAND_WAIT_S` for it to merge, saying each move; 1 when it did
    not land, with why. The wait ends too when the cards are held or the landing is no longer the card's."""
    _leads("landing a card")
    _known(root, ident)
    lead = _me(root)
    ledger = cards_ledger.read(root)
    if why := cards.held(root, ledger):
        raise ValueError(f"the cards are held, so nothing lands: {why}")
    landing = cards_ledger.landing(ledger["cards"].get(ident) or {})
    if landing.get("state") not in ("checks", "merged"):
        say(cards_land.propose(root, ident, lead, call=call))
        landing = cards_ledger.landing(cards_ledger.read(root)["cards"].get(ident) or {})
    number = str(landing.get("pr") or "")
    end = time.monotonic() + (0 if once else LAND_WAIT_S)
    while True:
        for line in cards_land.advance(root, call=call):
            say(line)
        ledger = cards_ledger.read(root)
        landing = cards_ledger.landing(ledger["cards"].get(ident) or {})
        if str(landing.get("pr") or "") != number or not landing:
            return _gone(root, ident, number, call)
        if landing.get("state") in ("merged", "failed"):
            break
        if why := cards.held(root, ledger):
            say(f"card {ident}: the cards were held ({why}); nothing merges pull request {number} until the next release")
            cards_run.listing(root)
            return 1
        if time.monotonic() >= end:
            say(f"card {ident}: still waiting ({landing.get('why') or 'checks'}); the runner merges it when they pass")
            break
        sleep(cards_run.POLL_S * 3)
    cards_run.listing(root)
    return 1 if landing.get("state") == "failed" else 0


def _gone(root: Path, ident: str, number: str, call: cards_land.Run) -> int:
    """What `land` says of pull request ``number`` that card ``ident`` no longer waits with: it merged and the runner settled the card, or it was
    withdrawn."""
    done = bool(number) and cards_land.merged(root, number, call)
    cards_run.listing(root)
    if done:
        say(f"card {ident}: pull request {number} merged, and the card is settled")
        return 0
    say(f"card {ident} no longer lands pull request {number}: it was graded lower, retried or dropped, and nothing here merges it")
    return 1


def _me(root: Path) -> str:
    """The name of the live session this command runs in, never registered again; Denied for a card runner's own session, which lands nothing."""
    client = Client(node_launch.default_state())
    with sessions.only_existing():
        found = sessions.connect(board=place.at_path(client, root), client=client).whoami()
    if found.harness == cards_keep.HARNESS:
        raise Denied(f"{found.name} is a card runner's session, which lands nothing: the lead that accepted the work lands it")
    return found.name


def _land(root: Path, args: argparse.Namespace) -> int:
    return land(root, args.card, once=args.once)


def _answer(root: Path, args: argparse.Namespace) -> int:
    """Answer the question the running agent of a card asked, as the runner's session it asked, from whichever lead reads it: a question
    waits in that session's inbox until its own wait is over, and a lead that comes in the meantime answers it."""
    _leads("answering a card's agent")
    text = _reason(args)
    each = _known(root, args.card)
    name = str(each.entry.get("delegate") or "")
    rec = store.load(name) if each.state == "running" and name else None
    if rec is None:
        raise ValueError(f"{args.card} is {each.state}: only a running card's agent is answered")
    client = Client(node_launch.default_state())
    with sessions.only_existing():
        me = sessions.connect(board=rec.board, client=client).whoami()
        if me.retired or me.parent or me.harness == cards_keep.HARNESS:
            raise ValueError(f"{me.name} is not a live main session: a lead answers its cards' agents")
        runner = sessions.connect(agent=rec.lead, board=rec.board, client=client)
        found = runner.whoami()
    if found.harness != cards_keep.HARNESS or found.parent or found.retired:
        raise ValueError(f"{name} answers to {rec.lead}, which is no card runner's session: its lead answers it")
    runner.post(name, "answer", text)
    caller.record("cards.answer", project=str(root), card=args.card, delegate=name)
    say(f"answered {name} as {rec.lead}")
    return 0


def _wait(root: Path, host: cards_run.Host) -> int:
    _leads("waiting on the session cards")
    while True:
        cards_run.watch(root, host)   # settles an ended run and yields the model, whether or not a runner is polling
        if found := cards_run.needs(root):
            break
        cards_run.pause(root, host)
    cards_run.listing(root)
    for line in found:
        say(line)
    return 0


def command(args: argparse.Namespace, start: Callable[[list[str]], int]) -> int:
    """Run the action ``args`` names; ``start`` is `poolhouse-agent`'s own command line, which the runner starts and stops agents by."""
    root = project_of(args.project)
    if args.action == "wait":
        return _wait(root, cards_run.Host(start))
    if args.action != "run":
        actions = {"list": _list, "check": _check, "show": _show, "next": _next, "split": _split, "release": _release, "hold": _hold,
                   "retry": _retry, "land": _land, "answer": _answer}
        return actions[args.action](root, args)
    _leads("running the session cards")
    if args.detach:
        words = ["cards", "run", "--project", str(root), "--idle-minutes", str(args.idle_minutes), *(["--once"] if args.once else [])]
        log = cards_ledger.folder() / "runner.log"
        with contextlib.chdir(root):   # it outlives the command and the folder that ran it, which may be a worktree removed later
            job = jobs.detach("poolhouse.agent_tasks", words, log=log, kind=JOB, home=cards_ledger.folder(), same_interpreter=True)
        say(f"the card runner runs as pid {job.pid}; its output is in {log}")
        return 0
    return cards_run.run(root, cards_run.Host(start, idle_s=args.idle_minutes * 60), say, once=args.once)
