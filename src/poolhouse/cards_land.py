"""Landing a card's accepted work, everything after the lead's judgement: `propose` pushes the delegate's branch, opens its pull request into the
development branch and records the lead's review of the exact commit it graded; `advance` waits for the required checks, merges, brings the primary
checkout up to the merge and starts the runtime build when the project is the one Poolhouse runs from.

The judgement stays the lead's: only a card a lead's checked `correct` grade accepted is proposed, the review is the lead's own `scripts/lead-review`
run from its own session (which refuses an author and anyone it started), and a merge happens only on the exact commit reviewed with every required
check passed, never with `--admin`. `advance` needs no session: once the review is recorded, the runner, a later lead or `cards land` itself carries
it on, and a failure is kept on the card for the next lead to read (`poolhouse.cards_run.needs`).
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import cards, cards_ledger, delegate_store as store, devbranch, runtime_trust

__all__ = ["Run", "advance", "body", "note", "propose", "run"]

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
    """The review note of delegate ``name``'s work: the last checked grade, its critique and what each check showed. ValueError unless that
    grade is a `correct` of ``reviewer``, the session that records the review: the accept is the grader's own."""
    grades = [each for each in store.graded(name)["grades"] if each.get("kind") == "grade" and each.get("verified")]
    if not grades:
        raise ValueError(f"{name} has no checked grade: `poolhouse-delegate grade {name} correct --critique TEXT --check \"RUN => SAW\"`")
    last = grades[-1]
    if last.get("grader") != reviewer or last.get("verdict") != "correct":
        raise ValueError(f"the last checked grade of {name} is {last.get('grader')}'s {last.get('verdict')}: the lead that accepted the work "
                         f"lands it, and {reviewer} did not")
    checks = "; ".join(f"{each['what']} => {each['result']}" for each in last.get("checks") or [])
    return f"Graded {last['verdict']} by {last['grader']}: {last['critique']}\nChecks: {checks}"


def body(card: cards.Card, name: str, model: str) -> str:
    """The pull request's description: the card, who worked it on what, and the delegate as its author."""
    return (f"Session card {card.id}, worked by the local model ({model or 'unknown'}) as delegate {name} and graded by its lead. "
            f"{card.title}.\n\nAuthor-agent: {name}\n")


def _entry(root: Path, ident: str) -> dict[str, Any]:
    entry = cards_ledger.read(root)["cards"].get(ident) or {}
    if entry.get("state") != "accepted":
        raise ValueError(f"card {ident} is {entry.get('state') or 'not run'}: a lead's checked `correct` grade accepts it before it lands")
    return entry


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
    entry = _entry(root, ident)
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
    code, said = shell([sys.executable, str(review), number, commit, "--verdict", "accept", "--note", reviewed], root)
    if code:
        raise ValueError(f"the review of pull request {number} was not recorded: {_first(said)}")
    cards_ledger.edit(root, lambda ledger: ledger["cards"][ident].update(landing={"pr": number, "commit": commit, "state": "checks", "why": ""}))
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


def _advanced(root: Path, landing: dict[str, Any], shell: Run) -> dict[str, Any]:
    number, commit = str(landing["pr"]), str(landing["commit"])
    code, said = shell(["gh", "pr", "view", number, "--json", "state,headRefOid,mergeCommit"], root)
    if code:
        return {**landing, "why": f"pull request {number} could not be read: {_first(said)}"}
    found = json.loads(said)
    if found.get("state") == "MERGED":
        merged = str((found.get("mergeCommit") or {}).get("oid") or "")
        return {**landing, "state": "merged", "merged": merged, "why": _after(root, merged, shell)}
    if found.get("state") != "OPEN":
        return {**landing, "state": "failed", "why": f"pull request {number} is {str(found.get('state')).lower()}"}
    if found.get("headRefOid") != commit:
        return {**landing, "state": "failed", "why": f"pull request {number} moved to {str(found.get('headRefOid'))[:12]}: a new commit needs a new "
                                                     "grade and review"}
    state, why = _checks(root, number, shell)
    if state != "pass":
        return {**landing, "state": "failed" if state == "fail" else "checks", "why": why}
    code, said = shell(["gh", "pr", "merge", number, "--merge", "--delete-branch", "--match-head-commit", commit], root)
    again, view = shell(["gh", "pr", "view", number, "--json", "state,mergeCommit"], root)
    found = json.loads(view) if again == 0 else {}
    if found.get("state") != "MERGED":   # a branch a worktree still holds is not deleted locally, and the merge is still done
        return {**landing, "why": f"the merge of pull request {number} was refused: {_first(said)}" if code else "merged; GitHub has not said so yet"}
    merged = str((found.get("mergeCommit") or {}).get("oid") or "")
    return {**landing, "state": "merged", "merged": merged, "why": _after(root, merged, shell)}


def advance(root: Path, *, shell: Run = run) -> list[str]:
    """Carry on each card of ``root`` whose reviewed pull request waits: merge it once its required checks pass, then bring the checkout and the
    runtime up to it. A sentence for each that moved; a failure stays on the card, where `needs` shows it to a lead."""
    said = []
    for ident, entry in cards_ledger.read(root)["cards"].items():
        landing = entry.get("landing") or {}
        if entry.get("state") != "accepted" or landing.get("state") != "checks":
            continue
        try:
            came = _advanced(root, landing, shell)
        except (OSError, ValueError, KeyError) as why:
            came = {**landing, "why": str(why)}
        if came != landing:
            cards_ledger.edit(root, lambda ledger, ident=ident, came=came: ledger["cards"][ident].update(landing=came))
            said.append(f"card {ident}: pull request {came['pr']} {came['state']}" + (f": {came['why']}" if came["why"] else ""))
    return said
