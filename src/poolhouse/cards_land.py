"""Landing a card's accepted work, everything after the lead's judgement: `propose` pushes the delegate's branch, opens its pull request into the
development branch and records the lead's review of the exact commit it graded; `advance` waits for the required checks, merges, brings the primary
checkout up to the merge and starts the runtime build when the project is the one Poolhouse runs from.

The judgement stays the lead's: only a card a lead's checked `correct` grade accepted is proposed, by that lead, whose own `scripts/lead-review` is
the review, and a merge happens only into the development branch, on the exact commit reviewed, with every required check passed, never with
`--admin`. `advance` needs no session. A landing holds only for the work it was proposed for (`cards_ledger.landing`): a lower grade, `cards retry`
and a hold stop it. A failure is kept on the card for the next lead to read (`poolhouse.cards_run.needs`).
"""

from __future__ import annotations

import functools
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import cards, cards_ledger, delegate_store as store, devbranch, runtime_trust

__all__ = ["Run", "advance", "body", "merged", "note", "propose", "run"]

Run = Callable[[list[str], Path], tuple[int, str]]
"""Runs one command in a folder: its exit status and what it printed."""
TIMEOUT_S = 300.0
FAILED = ("fail", "cancel")


def run(words: list[str], cwd: Path) -> tuple[int, str]:
    """``words`` run in ``cwd`` without a prompt, ended after `TIMEOUT_S`; its exit status and its output and errors."""
    try:
        done = subprocess.run(words, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=TIMEOUT_S, check=False,
                              stdin=subprocess.DEVNULL, env=None)
    except (OSError, subprocess.SubprocessError) as why:
        return 1, str(why)
    return done.returncode, (done.stdout + done.stderr).strip()


def _first(said: str) -> str:
    return next((line.strip() for line in said.splitlines() if line.strip()), "no reason given")[:300]


def note(name: str, reviewer: str) -> str:
    """The review note of delegate ``name``'s work: the last checked grade ``reviewer`` gave it, its critique and what each check showed. ValueError
    unless that is a `correct` and the last checked grade of all is one too: the accept the review records is the reviewer's own."""
    grades = [each for each in store.graded(name)["grades"] if each.get("kind") == "grade" and each.get("verified")]
    if not grades:
        raise ValueError(f"{name} has no checked grade: `poolhouse-delegate grade {name} correct --critique TEXT --check \"RUN => SAW\"`")
    last = grades[-1]
    own = next((each for each in reversed(grades) if each.get("grader") == reviewer), {})
    if last.get("verdict") != "correct" or own.get("verdict") != "correct":
        raise ValueError(f"the last checked grade of {name} is {last.get('grader')}'s {last.get('verdict')}: the lead that accepted the work "
                         f"lands it, with its own checked `correct`, and {reviewer} has none that stands")
    checks = "; ".join(f"{each['what']} => {each['result']}" for each in own.get("checks") or [])
    return f"Graded {own['verdict']} by {own['grader']}: {own['critique']}\nChecks: {checks}"


def body(card: cards.Card, name: str, model: str) -> str:
    """The pull request's description: the card, who worked it on what, and the delegate as its author."""
    return (f"Session card {card.id}, worked by the local model ({model or 'unknown'}) as delegate {name} and graded by its lead. "
            f"{card.title}.\n\nAuthor-agent: {name}\n")


def _entry(root: Path, ident: str, reviewer: str) -> dict[str, Any]:
    """The entry of card ``ident``, which ``reviewer`` may propose now: its project is not held and the card is accepted by that lead."""
    ledger = cards_ledger.read(root)
    if why := cards.held(root, ledger):
        raise ValueError(f"the cards are held, so nothing lands: {why}")
    entry = ledger["cards"].get(ident) or {}
    if entry.get("state") != "accepted":
        raise ValueError(f"card {ident} is {entry.get('state') or 'not run'}: a lead's checked `correct` grade accepts it before it lands")
    if entry.get("accepted_by") != reviewer:
        raise ValueError(f"card {ident} is accepted by {entry.get('accepted_by') or 'no session on record'}: the lead that accepted the work lands "
                         f"it, and {reviewer} did not (a checked `correct` grade takes over from a lead that has ended)")
    return entry


def _same(entry: dict[str, Any], ident: str, work: tuple[str, str, str], number: str) -> None:
    """ValueError unless ``entry`` of card ``ident`` still holds ``work`` (delegate, commit, lead) accepted, as it did when pull request
    ``number`` was begun."""
    if entry.get("state") != "accepted" or (entry.get("delegate"), entry.get("commit"), entry.get("accepted_by")) != work:
        raise ValueError(f"card {ident} changed while pull request {number} was proposed (graded lower, retried or dropped): nothing here merges "
                         "it, so close it")


def _number(root: Path, branch: str, dev: str, text: tuple[str, str], shell: Run) -> str:
    """The open pull request of ``branch`` into ``dev``, opened with the title and description ``text`` when there is none."""
    code, said = shell(["gh", "pr", "list", "--head", branch, "--base", dev, "--state", "open", "--json", "number"], root)
    found = json.loads(said) if code == 0 and said.startswith("[") else []
    if found:
        return str(found[0]["number"])
    code, said = shell(["gh", "pr", "create", "--base", dev, "--head", branch, "--title", text[0], "--body", text[1]], root)
    if code:
        raise ValueError(f"the pull request of {branch} was not opened: {_first(said)}")
    return said.strip().rstrip("/").rsplit("/", 1)[-1]


def propose(root: Path, ident: str, reviewer: str, *, shell: Run = run) -> str:
    """Push the accepted work of card ``ident``, open its pull request and record the review of its commit by ``reviewer``, the session this runs
    in, which must be the one whose checked grade accepted it; what was done, as a sentence. The card is then `landing` until `advance` merges
    it."""
    entry = _entry(root, ident, reviewer)
    name, branch, commit = str(entry.get("delegate")), str(entry.get("branch") or ""), str(entry.get("commit") or "")
    reviewed = note(name, reviewer)
    card = next((each for each in cards.load(root)[0] if each.id == ident), None)
    if card is None or not branch or not commit:
        raise ValueError(f"card {ident} has no branch and commit to land")
    code, tip = shell(["git", "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"], root)
    if code or tip.strip() != commit:
        raise ValueError(f"branch {branch} is at {tip.strip()[:12] or 'nothing'}, not the graded {commit[:12]}: a new commit needs a new grade")
    dev = devbranch.development_branch(root)
    code, said = shell(["git", "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}"], root)
    if code:
        raise ValueError(f"{branch} was not pushed: {_first(said)}")
    rec = store.load(name)
    number = _number(root, branch, dev, (f"card {card.id}: {card.title}", body(card, name, rec.model if rec else "")), shell)
    review = root / "scripts" / "lead-review"
    if not review.is_file():
        raise ValueError(f"pull request {number} is open; this project has no scripts/lead-review to record the review with")
    work = (name, commit, reviewer)
    _same(cards_ledger.read(root)["cards"].get(ident) or {}, ident, work, number)   # no review is recorded of work withdrawn since
    code, said = shell([sys.executable, str(review), number, commit, "--verdict", "accept", "--note", reviewed], root)
    if code:
        raise ValueError(f"the review of pull request {number} was not recorded: {_first(said)}")

    def keep(ledger: dict[str, Any]) -> None:
        found = ledger["cards"].get(ident) or {}
        _same(found, ident, work, number)
        found["landing"] = {"pr": number, "delegate": name, "commit": commit, "state": "checks", "why": ""}

    cards_ledger.edit(root, keep)
    return f"card {ident}: pull request {number} is open and reviewed at {commit[:12]}; it merges when its required checks pass"


def _checks(root: Path, number: str, shell: Run) -> tuple[str, str]:
    """``(pass | wait | fail, why)`` of the required checks of pull request ``number``."""
    code, said = shell(["gh", "pr", "checks", number, "--required", "--json", "name,bucket"], root)
    try:
        found = json.loads(said) if said.startswith("[") else []
    except ValueError:
        found = []
    if not found:
        return "wait", "no required check has reported yet" if code in (0, 8) else _first(said)
    if failed := [each["name"] for each in found if each.get("bucket") in FAILED]:
        return "fail", f"required check(s) failed: {', '.join(failed)}"
    if waiting := [each["name"] for each in found if each.get("bucket") != "pass" and each.get("bucket") != "skipping"]:
        return "wait", f"waiting for {', '.join(waiting)}"
    return "pass", ""


def _after(root: Path, merged: str, shell: Run) -> str:
    """Bring the primary checkout up to ``merged`` and, when this project is the one the runtime is built from, start that build: what came of
    each. The runner then runs the new code by itself (`poolhouse.cards_keep.code`)."""
    said = []
    sync = root / "scripts" / "primary_sync.py"
    if sync.is_file():
        said.append(_first(shell([sys.executable, str(sync), "--dev", devbranch.development_branch(root), "--sha", merged], root)[1]))
    primary = runtime_trust.recorded_primary()
    if primary is not None and primary.resolve() == root.resolve():
        code, out = shell([sys.executable, "-I", "-m", "poolhouse.runtime_cli", "ensure", "--background"], root)
        said.append(_first(out) if code == 0 else f"the runtime build did not start: {_first(out)}")
    return "; ".join(said)


def merged(root: Path, number: str, shell: Run) -> bool:
    """Whether GitHub says pull request ``number`` has merged; False when it cannot be asked."""
    code, said = shell(["gh", "pr", "view", number, "--json", "state"], root)
    try:
        return code == 0 and json.loads(said).get("state") == "MERGED"
    except ValueError:
        return False


def _advanced(root: Path, landing: dict[str, Any], stands: Callable[[], bool], shell: Run) -> dict[str, Any]:
    """What becomes of ``landing``, which is merged only while ``stands`` says so at the moment the merge is asked."""
    number, commit = str(landing["pr"]), str(landing["commit"])
    state, why = _checks(root, number, shell)
    # read after the checks, so the base and the head are as they stand when the merge is asked
    code, said = shell(["gh", "pr", "view", number, "--json", "state,headRefOid,baseRefName,mergeCommit"], root)
    if code:
        return {**landing, "why": f"pull request {number} could not be read: {_first(said)}"}
    found, dev = json.loads(said), devbranch.development_branch(root)
    if found.get("baseRefName") != dev:
        return {**landing, "state": "failed", "why": f"pull request {number} targets {found.get('baseRefName')}, not the development branch {dev}"}
    if found.get("state") == "MERGED":
        done = str((found.get("mergeCommit") or {}).get("oid") or "")
        return {**landing, "state": "merged", "merged": done, "why": _after(root, done, shell)}
    if found.get("state") != "OPEN":
        return {**landing, "state": "failed", "why": f"pull request {number} is {str(found.get('state')).lower()}"}
    if found.get("headRefOid") != commit:
        return {**landing, "state": "failed", "why": f"pull request {number} moved to {str(found.get('headRefOid'))[:12]}: a new commit needs a new "
                                                     "grade and review"}
    if state != "pass":
        return {**landing, "state": "failed" if state == "fail" else "checks", "why": why}
    if not stands():
        return landing
    code, said = shell(["gh", "pr", "merge", number, "--merge", "--delete-branch", "--match-head-commit", commit], root)
    again, view = shell(["gh", "pr", "view", number, "--json", "state,mergeCommit"], root)
    found = json.loads(view) if again == 0 else {}
    if found.get("state") != "MERGED":   # a branch a worktree still holds is not deleted locally, and the merge is still done
        return {**landing, "why": f"the merge of pull request {number} was refused: {_first(said)}" if code else "merged; GitHub has not said so yet"}
    done = str((found.get("mergeCommit") or {}).get("oid") or "")
    return {**landing, "state": "merged", "merged": done, "why": _after(root, done, shell)}


def _stands(root: Path, ident: str, landing: dict[str, Any]) -> bool:
    """Whether card ``ident`` still waits with ``landing`` in a project that is not held."""
    ledger = cards_ledger.read(root)
    return not cards.held(root, ledger) and cards_ledger.landing(ledger["cards"].get(ident) or {}) == landing


def _moved(root: Path, ident: str, was: dict[str, Any], came: dict[str, Any]) -> bool:
    """Keep ``came`` on card ``ident`` if it still waits with ``was``: what a grade, a retry, a listing or another `advance` changed meanwhile is
    never written over."""
    def change(ledger: dict[str, Any]) -> bool:
        entry = ledger["cards"].get(ident) or {}
        if cards_ledger.landing(entry) != was:
            return False
        entry["landing"] = came
        return True

    return bool(cards_ledger.edit(root, change))


def advance(root: Path, *, shell: Run = run) -> list[str]:
    """Carry on each card of ``root`` whose reviewed pull request waits: merge it once its required checks pass, then bring the checkout and the
    runtime up to it. Nothing moves while the cards are held. A sentence for each that moved; a failure stays on the card, where `needs` shows
    it to a lead."""
    ledger = cards_ledger.read(root)
    if cards.held(root, ledger):
        return []
    said = []
    for ident, entry in ledger["cards"].items():
        landing = cards_ledger.landing(entry)
        if landing.get("state") != "checks":
            continue
        try:
            came = _advanced(root, landing, functools.partial(_stands, root, ident, landing), shell)
        except (OSError, ValueError, KeyError) as why:
            came = {**landing, "why": str(why)}
        # a merge is said even when the card was dropped meanwhile: it happened
        if came != landing and (_moved(root, ident, landing, came) or came["state"] == "merged"):
            said.append(f"card {ident}: pull request {came['pr']} {came['state']}" + (f": {came['why']}" if came["why"] else ""))
    return said
