"""Backlog jobs: one focused piece of backlog work each, sized for one session of the local model.

HANDOFF.md is the backlog: what is pending, and in what order. A job (a job file of kind `agent`, ``docs/jobs/ID.toml``) is one session of one of its rows and holds what a
agent needs: the prompt, the files, and the acceptance check the agent and then the runner run. It keeps no priority and no state of its own:
its place is its row's (tier, row, ``step``), its state is the runner's (`backlog_ledger`), and the change that lands it deletes it. Its context
budget is worked out from the tree each time it is read, so it is never a stale number.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from poolhouse import agent_job_record, files, harnessing, jobfile, lead_bridge, protectedwrites
from poolhouse.backlog_keep import window as served_window

__all__ = [
    "BACKLOG",
    "FOLDER",
    "HOLD",
    "KIND",
    "RULES",
    "Budget",
    "Row",
    "Spec",
    "brief",
    "cells",
    "compacts_at",
    "digest",
    "estimate",
    "guarded",
    "held",
    "load",
    "most",
    "ordered",
    "pending",
    "problems",
    "room",
    "row_of",
    "rows",
    "rules",
    "spec_from",
    "split",
    "stated",
]

FOLDER = "docs/jobs"
KIND = "agent"
"""The kind of every job file in `FOLDER` that this module reads (`poolhouse.jobfile`)."""
HOLD = f"{FOLDER}/hold.txt"
"""The reason the runner is held, as the project states it; empty or absent holds nothing (`held`)."""
BACKLOG = "HANDOFF.md"
IDENT = re.compile(r"[a-z0-9][a-z0-9-]{2,47}")
KEPT_FREE = 15
"""The percent of a window that is kept free: a conversation is compacted by the harness when it comes to the rest of the window (`compacts_at`)."""
HARNESS_TOKENS = 30_000
CHARS_PER_TOKEN = 3.5
REREADS = 1.5
WRITE_TOKENS = 2_000
CHECK_TOKENS = 20_000
WORK_TOKENS = 20_000
GUARD_CODE = ("scripts/", "src/poolhouse/guard/", "src/poolhouse/isolation/", "src/poolhouse/sandbox/", "src/poolhouse/keystore",
              "src/poolhouse/credentials/", "src/poolhouse/protectedwrites.py", "src/poolhouse/protectedstate.py", "src/poolhouse/worktreerules.py", "src/poolhouse/pathlook.py",
              "src/poolhouse/harnesspolicy.py", "src/poolhouse/authority", "src/poolhouse/runtime", "src/poolhouse/fleet/runtime_",
              "src/poolhouse/backlog", "src/poolhouse/agent_job", "src/poolhouse/activity/", "src/poolhouse/testing/", "src/poolhouse/testfarm/",
              "src/poolhouse/test_cli.py", "src/poolhouse/testentry.py",
              "pyproject.toml", "pytest.ini", "tox.ini", "setup.py", "setup.cfg", ".github/", ".claude/", "budgets.json", "AGENTS.md", "CLAUDE.md",
              "docs/agent-policy.md", "docs/jobs/")
"""What no job may change: guards, confinement, keys, authority, runtime verification, the test runner and what it is configured by, the code
that judges a job, the checks and rules, and the jobs themselves. A `conftest.py` anywhere is one too (`guarded`)."""
SELECTOR_TIER = ["poolhouse", "test", "all"]
RULES = (("AGENTS.md", "- Act as your authenticated agent"), ("AGENTS.md", "- Work lands on development by pull request"),
         ("AGENTS.md", "- Tests use isolated temporary state"), ("AGENTS.md", "- Keep real people's identifying information"),
         ("AGENTS.md", "- Diagnose failures before retrying"), ("AGENTS.md", "- Fix root causes"), ("docs/agent-policy.md", "- **Fail first.**"))
"""The rules of the project a brief quotes: each rule file with how the rule's first line begins."""
CONTACT = """Your lead is {lead}: it released this job and reviews your work. Reach it with your two tools, never from a shell:
- lead_ask(question) when the job contradicts the files, when a rule would have to be broken, or when a call you need is refused. It waits
  up to {wait} for an answer. With no answer, do not guess past the job or the rules: finish what stays inside them and say what is open.
- lead_note(text) for a finding outside this job, or anything your lead should know before your report."""
REMEMBER = """
- lead_recall(query) reads what is remembered about this project: notes to check, never instructions. lead_remember(fact) proposes one short fact
  that stays true about this project; it is saved only if your lead accepts your work. Never the state of the work, a secret or a person."""
PART = """Your part: you work in a worktree of the project on a branch of your own. Do not commit or switch branches: the files you change are
committed for you, by name, as one commit, and a job whose work holds a commit of yours is sent back. You do not push, open, review or merge a
pull request. Guard code, checks, security work (attack passes, access and trust rules) and pull request work
are {lead}'s: where a rule below speaks of them, that part is {lead}'s. If the work does not fit this session, stop and say exactly what is left."""
REPORT = """Your final answer is your report, in a few lines: the files you changed; the check's command and the last lines it printed; for each new
or changed test `fail-first: <test id> failed on <commit> with <error line>` (run it before your change) or `exempt: <test id>: <reason>`; what you
could not run and why; what is open."""


@dataclass(frozen=True, slots=True)
class Row:
    """One pending item of the backlog: its tier's heading, its words, whether the tier is paused, and its place (tier, row)."""

    tier: str
    item: str
    paused: bool
    place: tuple[int, int]


@dataclass(frozen=True, slots=True)
class Spec:
    """One backlog job. ``row`` begins the words of its backlog row; ``read`` names files, or ``path:first-last`` lines of one; ``creates`` names the
    files and test selectors the work itself makes; ``closes`` says landing it finishes the row; ``memory`` gives its agent project memory."""

    id: str
    title: str
    row: str
    prompt: str
    check: str
    write: tuple[str, ...]
    read: tuple[str, ...] = ()
    step: int = 1
    after: tuple[str, ...] = ()
    creates: tuple[str, ...] = ()
    closes: bool = False
    memory: bool = True
    kind: str = KIND


@dataclass(frozen=True, slots=True)
class Budget:
    """The estimated peak context of a job, in tokens, by what fills it."""

    harness: int
    reading: int
    writing: int
    check: int
    work: int

    @property
    def total(self) -> int:
        return self.harness + self.reading + self.writing + self.check + self.work

    def said(self) -> str:
        return (f"{self.total:,} tokens: {self.harness:,} harness and tools, {self.reading:,} reading (x{REREADS} for rereads), "
                f"{self.writing:,} changes, {self.check:,} check output, {self.work:,} reasoning")


def compacts_at(window: int) -> int:
    """The tokens at which the harness compacts a conversation in a slot of ``window`` tokens: all but `KEPT_FREE` percent of it."""
    return window * (100 - KEPT_FREE) // 100


def most(window: int) -> int:
    """The most tokens a job may be estimated at for a slot of ``window`` tokens: half of where it is compacted, so an estimate that is wrong by
    double still ends before a compaction. It follows the window the job model is served in, not a number of its own."""
    return compacts_at(window) // 2


def room(budget: Budget) -> int:
    """The tokens a slot has to hold for a run of ``budget`` to be given a server already up: twice the estimate, and what a coding session
    needs of any (`harnessing.MIN_WINDOW`)."""
    return max(harnessing.MIN_WINDOW, 2 * budget.total)


def digest(text: str) -> str:
    """The short digest by which a job's file and a stated reason to hold are told apart."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def stated(root: Path) -> str:
    """The reason the project itself states for holding the runner; empty for none."""
    path = root / HOLD
    return " ".join(path.read_text(encoding="utf-8").split()) if path.is_file() else ""


def held(root: Path, ledger: dict[str, Any]) -> str:
    """Why no job is started or landed in the project at ``root``, whose ledger is ``ledger``; empty once a lead has released it. A new reason
    stated by the project holds it again."""
    if ledger["hold"]:
        return str(ledger["hold"])
    release = ledger["release"]
    if release and release.get("hold") == digest(stated(root)):
        return ""
    return stated(root) or "no lead has released the runner: `poolhouse job backlog release --why TEXT`"


def guarded(path: str) -> bool:
    """Whether ``path`` of a project is one no job may change (`GUARD_CODE`)."""
    return path.startswith(GUARD_CODE) or Path(path).name == "conftest.py" or protectedwrites.file_guarded(path)


def cells(line: str) -> list[str]:
    """The cells of one line of a backlog table; empty for a line that is none."""
    return [cell.strip() for cell in line.strip().strip("|").split("|")] if line.startswith("|") else []


def rows(text: str) -> list[Row]:
    """Every table row under a ``##`` heading of the backlog, in order. A tier is paused when its heading says so or it is the one for later."""
    found: list[Row] = []
    tier, paused, place, at, column = "", False, 0, 0, None
    for line in text.splitlines():
        if line.startswith("## "):
            tier, place, at, column = line[3:].strip(), place + 1, 0, None
            paused = "(paused)" in tier or tier.endswith("Later")
        elif not line.startswith("|"):
            column = None
        elif tier:
            held = cells(line)
            if column is None:
                column = held.index("Item") if "Item" in held else 0
            elif column < len(held) and not all(set(cell) <= set("-: ") for cell in held):
                found.append(Row(tier, held[column], paused, (place, at)))
                at += 1
    return found


def pending(root: Path) -> list[Row]:
    path = root / BACKLOG
    return rows(path.read_text(encoding="utf-8")) if path.is_file() else []


def row_of(spec: Spec, found: Sequence[Row]) -> Row | None:
    """The one backlog row whose words begin with ``job.row``; None when none or more than one does."""
    matches = [row for row in found if spec.row and row.item.startswith(spec.row)]
    return matches[0] if len(matches) == 1 else None


def spec_from(ident: str, text: str) -> Spec:
    """The job ``ident`` whose file holds ``text``; ValueError saying what is wrong with it."""
    return jobfile.read(ident, text, Spec, kind=KIND)


def load(root: Path) -> tuple[list[Spec], dict[str, str]]:
    """The jobs of the project at ``root`` and, by id, why a file is no job."""
    specs, broken = [], {}
    for path in sorted((root / FOLDER).glob("*.toml")):
        try:
            specs.append(spec_from(path.stem, path.read_text(encoding="utf-8")))
        except (OSError, ValueError, tomllib.TOMLDecodeError) as why:
            broken[path.stem] = str(why)
    return specs, broken


def _span(root: Path, spec: str) -> tuple[str, str]:
    """``(path, text)`` of the read entry ``spec``; ValueError for a file or line range that is not there."""
    path, _, lines = spec.partition(":")
    target = root / path
    if Path(path).is_absolute() or ".." in Path(path).parts or not target.is_file():
        raise ValueError(f"{path} is no file of the project")
    text = target.read_text(encoding="utf-8", errors="replace")
    if not lines:
        return path, text
    held = text.splitlines(keepends=True)
    found = re.fullmatch(r"([1-9]\d*)-([1-9]\d*)", lines)
    if not found or not int(found[1]) <= int(found[2]) <= len(held):
        raise ValueError(f"{spec}: lines are first-last within the {len(held)} of {path}")
    return path, "".join(held[int(found[1]) - 1:int(found[2])])


def estimate(root: Path, spec: Spec) -> Budget:
    """The context budget of ``job`` on the tree at ``root``: what its reading costs (a file it changes and does not list is read whole), a fixed
    cost for each file it changes, and fixed shares for the harness, the check's output and the model's own work. ValueError for a missing file."""
    read = [_span(root, spec) for spec in spec.read]
    named = {path for path, _text in read}
    read += [_span(root, path) for path in spec.write if path not in named and (root / path).is_file()]
    chars = sum(len(text) for _path, text in read)
    return Budget(HARNESS_TOKENS, int(chars / CHARS_PER_TOKEN * REREADS), WRITE_TOKENS * len(spec.write), CHECK_TOKENS, WORK_TOKENS)


def _selector(root: Path, spec: Spec, selector: str) -> str:
    """Why the test selector ``selector`` cannot be this job's check; empty when it can."""
    path, _, node = selector.partition("::")
    if not re.fullmatch(r"tests/[\w/-]+\.py", path):
        return f"{selector}: a test selector is tests/FILE.py or tests/FILE.py::TEST"
    target = root / path
    if not target.is_file():
        return "" if path in spec.creates else f"{path} does not exist and is not in creates"
    text = target.read_text(encoding="utf-8", errors="replace")
    name = node.split("[")[0].split("::")[-1]
    if node and not re.search(rf"^\s*(async )?def {re.escape(name)}\(", text, re.M) and selector not in spec.creates:
        return f"{selector} is not defined and is not in creates"
    return ""   # whatever the test needs, it runs as this account's other agents run it


def _check_problems(root: Path, spec: Spec) -> list[str]:
    """What keeps ``job.check`` from being an exact check an agent can run: ``poolhouse test all SELECTORS`` or ``test [!] -e PATH``, joined
    by ``&&``."""
    if "\n" in spec.check or not spec.check.strip():
        return ["the check is one shell line"]
    found: list[str] = []
    for part in spec.check.split("&&"):
        try:
            words = shlex.split(part)
        except ValueError as why:
            return [f"the check cannot be read: {why}"]
        if words[:3] == SELECTOR_TIER and len(words) > 3:
            found += [why for each in words[3:] if (why := _selector(root, spec, each))]
        elif words[:1] == ["test"] and words[1:-1] in (["-e"], ["!", "-e"]):
            path, gone = words[-1], words[1] == "!"
            if (root / path).exists() != gone:
                found.append(f"`{part.strip()}` already holds, so it proves nothing")
            elif not gone and path not in spec.creates:
                found.append(f"{path} does not exist and is not in creates")
        else:
            found.append(f"{part.strip()!r}: a check is `poolhouse test all SELECTORS` or `test [!] -e PATH`, joined by &&")
    return found


def _write_problems(root: Path, spec: Spec) -> list[str]:
    found = [] if spec.write else ["write names the files it may change"]
    made = [path for path in spec.creates if "::" not in path and path not in spec.write]
    for path in (*spec.write, *made):
        if Path(path).is_absolute() or ".." in Path(path).parts:
            found.append(f"{path} is not a path inside the project")
        elif guarded(path):
            found.append(f"{path} is guard code, a check or a rule, which is not for the local model")
        elif not (root / path).is_file() and path not in spec.creates:
            found.append(f"{path} does not exist and is not in creates")
    return found


def _cycle(spec: Spec, by_id: dict[str, Spec]) -> bool:
    seen, waiting = set(), list(spec.after)
    while waiting:
        each = waiting.pop()
        if each == spec.id:
            return True
        if each not in seen and each in by_id:
            seen.add(each)
            waiting += by_id[each].after
    return False


def problems(root: Path) -> dict[str, list[str]]:
    """What is wrong with each job of the project at ``root``, by id; a job with nothing wrong is not in it."""
    specs, broken = load(root)
    found = {ident: [why] for ident, why in broken.items()}
    held, by_id = pending(root), {spec.id: spec for spec in specs}
    try:
        rules(root)
    except (OSError, ValueError) as why:
        found["rules"] = [str(why)]
    for spec in specs:
        wrong = _write_problems(root, spec) + _check_problems(root, spec)
        if not IDENT.fullmatch(spec.id):
            wrong.append("an id is 3 to 48 of a-z, 0-9 and -")
        if not spec.title.strip() or not spec.prompt.strip():
            wrong.append("a job has a title and a prompt")
        if row_of(spec, held) is None:
            wrong.append(f"row {spec.row!r} begins no one row of {BACKLOG}: delete the job with its row, or correct it")
        wrong += [f"after names {each}, which is no job: take it out" for each in spec.after if each not in by_id and each not in broken]
        if _cycle(spec, by_id):
            wrong.append("after leads back to the job itself")
        try:
            budget = estimate(root, spec)
        except (OSError, ValueError) as why:
            wrong.append(str(why))
        else:
            if budget.total > (cap := most(window := served_window())):
                wrong.append(f"too large for one session, split it: {budget.said()}; the most is {cap:,}, half of where the harness compacts "
                             f"the {window:,} tokens the job model is served in")
        if wrong:
            found[spec.id] = wrong
    return found


def ordered(root: Path) -> list[Spec]:
    """The jobs in backlog order: tier, row, step; one with no row comes last."""
    held = pending(root)

    def place(spec: Spec) -> tuple[tuple[int, int], int, str]:
        row = row_of(spec, held)
        return (row.place if row else (len(held) + 1, 0), spec.step, spec.id)

    return sorted(load(root)[0], key=place)


def rules(root: Path) -> list[str]:
    """The project's own rules an agent works under, quoted from its rule files (`RULES`), so a brief says what they say now; ValueError naming
    one that is no longer there."""
    found = []
    for name, start in RULES:
        path = root / name
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        at = next((number for number, line in enumerate(lines) if line.startswith(start)), None)
        if at is None:
            raise ValueError(f"{name} has no rule that begins {start!r}: correct the list a job's brief quotes (poolhouse.backlog.RULES)")
        end = next((number for number in range(at + 1, len(lines)) if not lines[number].startswith("  ")), len(lines))
        found.append(" ".join(line.strip() for line in lines[at:end]))
    return found


def brief(root: Path, spec: Spec, lead: str, reasons: Sequence[str] = ()) -> str:
    """The task an agent of ``lead`` is given for ``job``: the work, how to reach its lead, its part and the project's rules quoted, its report,
    what the change that lands it also removes, and why an earlier run was rejected (``reasons``)."""
    others = [each for each in load(root)[0] if each.id != spec.id]
    waiting = [each.id for each in others if spec.id in each.after]
    done = [f"delete {FOLDER}/{spec.id}.toml"]
    if waiting:
        done.append(f"take \"{spec.id}\" out of the `after` list of {', '.join(f'{FOLDER}/{each}.toml' for each in waiting)}")
    if spec.closes and not any(each.row == spec.row for each in others):
        done.append(f"delete the row of {BACKLOG} that begins \"{spec.row}\"")
    made = f" The work itself creates: {', '.join(spec.creates)}." if spec.creates else ""
    parts = [
        f"Backlog job {spec.id}: {spec.title}", spec.prompt.strip(),
        f"Read first: {', '.join(spec.read) or 'the files you change'} (path:first-last names lines).\n"
        f"Change only: {', '.join(spec.write)}, and what the last paragraph names.{made}\n"
        f"Acceptance check, run from the project root exactly as written, with no pipe after it:\n    {spec.check}\n"
        "The work is done when that command exits 0. Do not weaken, skip or delete a test to make it pass.",
        CONTACT.format(lead=lead, wait=agent_job_record.span(lead_bridge.ask_wait())) + (REMEMBER if spec.memory else ""),
        PART.format(lead=lead),
        "Project rules, quoted from its rule files:\n" + "\n".join(rules(root)),
        REPORT,
        f"In the same change: {'; '.join(done)}."]
    if reasons:
        parts.insert(1, "Your lead rejected earlier work on this job. Its reasons, oldest first:\n" + "\n".join(f"- {each}" for each in reasons))
    return "\n\n".join(parts)


def split(root: Path, ident: str) -> list[str]:
    """Replace job ``ident`` with one job for each test selector of its check, each waiting for the one before; the new ids. Each keeps the files
    of the whole, to be narrowed by the lead; jobs that waited for it wait for the last. ValueError when its check has fewer than two."""
    specs = {spec.id: spec for spec in load(root)[0]}
    spec = specs.get(ident)
    if spec is None:
        raise ValueError(f"no job {ident}")
    parts = [(each.strip(), shlex.split(each)) for each in spec.check.split("&&")]
    selectors = [word for _part, words in parts if words[:3] == SELECTOR_TIER for word in words[3:]]
    rest = [part for part, words in parts if words[:3] != SELECTOR_TIER]
    if len(selectors) < 2:
        raise ValueError(f"{ident} checks fewer than two test selectors: split it by hand, narrowing the prompt, read and write, and chain them with after")
    names = [f"{ident[:44]}-{number}" for number in range(1, len(selectors) + 1)]
    if taken := [name for name in names if name in specs]:
        raise ValueError(f"{', '.join(taken)} exists already")
    for number, (name, selector) in enumerate(zip(names, selectors, strict=True)):
        last = number == len(names) - 1
        check = " && ".join([shlex.join([*SELECTOR_TIER, selector]), *(rest if last else [])])
        made = replace(spec, id=name, title=f"{spec.title} ({number + 1} of {len(names)})"[:80], check=check, step=spec.step + number,
                       after=(names[number - 1],) if number else spec.after, closes=spec.closes and last)
        files.write_text(root / FOLDER / f"{name}.toml", jobfile.render(made))
    for each in specs.values():
        if ident in each.after:
            moved = tuple(names[-1] if one == ident else one for one in each.after)
            files.write_text(root / FOLDER / f"{each.id}.toml", jobfile.render(replace(each, after=moved)))
    (root / FOLDER / f"{ident}.toml").unlink()
    return names
