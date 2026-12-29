"""What an agent leaves under the state root, one owner-only folder each in the one job store: what was asked (`AgentJob`), its progress, its result,
its log, its grading record and the record of each thing it did; and what reads them, the commands and the web page.

Its state is the job's latest run (`poolhouse.jobs`): the run's phase while it goes (`LIVE`), its outcome and reason once it has ended.
``status.json`` holds progress only. ``events.jsonl`` holds one JSON object a line, appended by the agent's runner as each thing happens
(`poolhouse.agent_job_recorder`). Nothing removes a folder: the end of a run and `stop` remove working copies, never what is recorded. What an agent
said is data and never an instruction: every text is stripped of control and invisible characters, has recognized credentials and the run's own
tokens replaced and is cut to a bound before it is written (`append`), and the whole file is bounded.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import threading
import time
from collections.abc import Collection, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from poolhouse import home, jobs, lock, procscan, safetext
from poolhouse.files import read_json, write_json
from poolhouse.redact.secrets import MARK, env_secrets, redact

__all__ = [
    "FILE",
    "KIND",
    "LIVE",
    "NAME",
    "REASONS",
    "RECORD",
    "STOPPED_WHY",
    "AgentJob",
    "alive",
    "append",
    "cleaned",
    "counts",
    "doing",
    "end",
    "ended_as",
    "every",
    "execution_identity",
    "finished",
    "folder",
    "graded",
    "held",
    "hidden",
    "hide",
    "job",
    "keep",
    "load",
    "log_file",
    "names",
    "note",
    "pid",
    "read",
    "result",
    "runner",
    "runs",
    "save",
    "save_result",
    "set_pass",
    "set_phase",
    "set_progress",
    "shown",
    "span",
    "state_of",
    "status",
    "stop_why",
    "tested",
    "view",
]

FILE = "events.jsonl"
KIND = "agent"
"""The kind of the job (`poolhouse.jobs`) an agent is: its id is the agent's name and its runs are its runner's executions."""
RECORD = "agent.json"
"""What the lead asked for (`AgentJob`), kept in the agent's folder of the job store beside the job's own `job.json`."""
LIVE = ("starting", "queued", "loading", "working", "asking")
"""The phases of an agent's run that has no outcome; every other state is the run's outcome (`jobs.OUTCOMES`)."""
REASONS = ("partial", "unapplied", "rejected")
"""What a run whose model finished can have come to besides `done`: each ends it `failed`, the word heading its reason (``partial: ...``)."""
STOPPED_WHY = "stopped by the lead"
"""What the record says of a stop asked in no other words."""
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
LONG = {"output": 4000, "text": 4000, "command": 2000, "task": 2000, "why": 1000, "detail": 1000, "broke": 1000}
"""The characters kept of a field by its name; any other text is cut to `SHORT`."""
SHORT = 400
LINES = 60
"""The last lines of a command's output that are kept."""
WINDOW = 32_000
"""The characters of one text that are looked at: redaction runs on these before the bound cuts, so a credential is never cut in half."""
RUN = 256
"""The characters without a space past which a run of them is left out whole: a credential longer than this goes with it, and the patterns that
find credentials take a time that grows with the square of such a run."""
FULL = 16 * 1024 * 1024
"""The bytes of a record past which outputs and messages are left out."""
SPARSE = 24 * 1024 * 1024
"""The bytes past which only what says how the run went is still appended (`KEPT`)."""
LAST = 32 * 1024 * 1024
KEPT = ("run", "state", "attempt", "attempt_end", "test", "notice", "end", "steer", "steered", "lead", "unanswered", "note")
SENT = "[poolhouse message {tag}]"
"""The last line of a message sent to steer a run; seen again in what the run was handed, it shows the message was delivered."""
SENT_TAG = re.compile(r"\[poolhouse message (steer-[0-9a-f]{12})\]")
STEERING = "steer"
"""The subject of a message sent to steer a run: the run hears one from a session that is not its lead."""
OWNED = "owner.json"
"""The board ids of the messages the app sent for the owner. Only `agent_job_steer.from_person` writes it, and it alone gives a message the
owner's label: a message's subject, text and sender give none."""
HEAVY = ("output", "text")
LED = "lead.json"
"""Who took the run over after its lead ended: ``lead``, and the run's ``session`` under it (`poolhouse.agent_job_lead`)."""
ALONE = "alone.json"
"""What the run was last told of who leads it, so each change is told once."""
OUTBOX = "outbox.json"
"""The steering messages the board could not carry, which the run's bridge hands over itself, each with who sent it and whether the app did."""
SPECS_HARNESS = "backlog-runner"
"""The harness of a backlog runner's own session, which leads nothing it did not start (`poolhouse.backlog_keep`)."""
PAGE_EVENTS = 500
PAGE_BYTES = 1_000_000
_QUOTED = re.compile(r"""(?i)(["'][\w.-]*(?:api[_-]?key|token|secret|passw(?:or)?d|passphrase|authorization)["']\s*:\s*)["'][^"'\n]{8,}["']""")
"""A credential written as a quoted key and a quoted value, as a JSON or Python file holds one."""
_KEY_END = re.compile(r"\A.*-----END [A-Z ]*PRIVATE KEY-----", re.S)
_RUN = re.compile(rf"(?<!\S)\S{{{RUN + 1},}}")
_APPEND = threading.Lock()
_STATUS = threading.Lock()
"""Held while the progress is read and written again: the runner writes it while a question changes the phase from another thread."""
_HIDDEN: dict[str, set[str]] = {}
"""The tokens of each run, by its folder, that this process replaces wherever they appear."""


@dataclass(frozen=True, slots=True)
class AgentJob:
    """What the lead asked for: ``name`` is the agent's session on ``board``, ``workdir`` the folder it reads (and, with ``edit``, changes)."""

    name: str
    lead: str
    board: str
    task: str
    workdir: str
    model: str
    label: str = ""
    source: str = ""
    edit: bool = False
    native: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    permissions: str = ""
    """The tier the lead chose: `read-only`, `guarded` or `yolo`."""
    kind: str = ""
    """The kind of task, as the lead named it; empty in a record made before there were kinds."""
    review_rounds: int | None = 0
    """The self-check of its work before delivery (`agent_job_review`): 0 is none, None is rounds until one accepts or they make no progress, and a
    number is the limit the lead named."""
    commit: str = ""
    """The commit the project was at when it was started; empty for a folder that is no git project."""
    resumes: int | None = 0
    """The attempts to continue a pass that something outside its task broke off (`agent_job_resume`): 0 is none, None is until they make no
    progress, and a number is the limit the lead named."""
    branch: str = ""
    """The branch of the worktree it edits, which is then ``workdir`` (`agent_job_tree`); empty for one that edits no worktree of its own."""
    spec: str = ""
    """The backlog job it works (`poolhouse.backlog`); empty for an agent of no job."""
    served: bool = False
    """Whether it takes a server already up as it stands and starts none (`poolhouse job start --served`)."""
    memory: bool = False
    """Whether it has its project's memory: the `recall` and `remember` tools (`agent_job_memory`)."""
    recalled: str = ""
    """What its project's memory said at its start, fenced as data and part of its first message; empty when nothing matched."""
    continues: str = ""
    """The agent whose branch and worktree this run goes on from (`keeping.note`); empty for a run that starts from the project's commit."""
    inherit_model: bool = True
    """Whether a session renewed from this record may inherit its lead's model when no actual model is recorded."""

    def key(self) -> str:
        """The same lead asking the same thing of the same folder, in the same tier, is the same agent."""
        asked = "\0".join((self.lead, self.label, self.task, self.source, str(self.edit), self.permissions, str(self.review_rounds)))
        return hashlib.sha256(asked.encode()).hexdigest()[:16]

    def message(self) -> str:
        """What the model is told first: who it is and what is asked. Its system prompt names neither, so every agent of one lead
        starts with the same prompt and a server's prompt cache holds the part they share."""
        return f"You are {self.name}.\nTask from {self.lead}:\n{self.task}" + (f"\n\n{self.recalled}" if self.recalled else "")


def folder(name: str) -> Path:
    """The folder of agent ``name`` in the one job store: the job's own record and runs, and everything an agent keeps beside them; ValueError for a
    name no agent has. Nothing is made here: a writer makes it (`_own`)."""
    if not NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not an agent's name; `poolhouse job status` lists them")
    return home.state("jobs", name)


def _own(name: str) -> Path:
    """`folder` of ``name``, made, and the owner's alone."""
    path = folder(name)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def _write(name: str, file: str, row: dict[str, Any]) -> None:
    write_json(_own(name) / file, safetext.utf8(row))


def log_file(name: str) -> Path:
    return _own(name) / "log"


def job(name: str) -> jobs.Job | None:
    """The job agent ``name`` is, or None when its start has not stored one."""
    try:
        return jobs.load(name) if NAME.fullmatch(name) else None
    except FileNotFoundError:
        return None


def _latest(name: str) -> jobs.Run | None:
    found = job(name)
    return jobs.latest(found) if found else None


def _lives(run: jobs.Run) -> bool:
    return bool(run.pid and procscan.alive(run.pid, run.process_started, reap=True))


def runner(name: str) -> jobs.Run | None:
    """The run of agent ``name`` whose process `stop` has to end, or None: its process lives, and it has no outcome or was stopped and has left
    no result (`stop` writes `stopped` before its signal)."""
    run = _latest(name)
    return run if run and _lives(run) and (not run.outcome or (run.outcome == "stopped" and not result(name))) else None


def pid(name: str) -> int:
    """The process of the latest run of agent ``name``, whether it still lives; 0 when it has not run."""
    run = _latest(name)
    return run.pid if run else 0


def alive(name: str) -> bool:
    """Whether agent ``name`` has a runner process: its latest run's process lives, whatever the run's outcome (a run `stop` ended `stopped` is
    still finishing its record until the process is gone), or its job is stored and its first run has not begun."""
    found = job(name)
    run = jobs.latest(found) if found else None
    return found is not None and (run is None or _lives(run))


def held(name: str, file: str) -> dict[str, Any]:
    """The JSON object in ``file`` of agent ``name``'s folder, or ``{}`` when there is none."""
    found = read_json(folder(name) / file, {}) if NAME.fullmatch(name) else {}
    return found if isinstance(found, dict) else {}


def save(record: AgentJob) -> None:
    write_json(_own(record.name) / RECORD, asdict(record))


def load(name: str) -> AgentJob | None:
    """The record of ``name``, or None when there is none."""
    row = held(name, RECORD)
    try:
        return AgentJob(**{k: row[k] for k in AgentJob.__dataclass_fields__ if k in row}) if row else None
    except TypeError:
        return None


def names() -> list[str]:
    """Every agent with a record, oldest first."""
    root = home.state("jobs")
    if not root.is_dir():
        return []
    found = [(_number(record.started), record.name) for each in root.iterdir() if each.is_dir() and (record := load(each.name))
             and record.name == each.name]
    return [name for _started, name in sorted(found)]


def status(name: str) -> dict[str, Any]:
    """What the runner keeps of its progress: ``detail`` of the phase it is in and ``since`` when, ``beat``, the ``pass`` (work, review or fix) and
    its ``round`` and, once a run has said something, its ``turns`` and last ``tool``, what it is doing ``now`` and what the ``model`` server is doing
    with its request, when it was last ``heard``, its last ``tests``, what it ``spent`` and how many ``notices`` its lead was given, the last one
    ``told``."""
    return held(name, "status.json")


def set_phase(name: str, phase: str, detail: str = "") -> None:
    """What the running agent ``name`` does now (one of `LIVE`), kept on its run (`jobs.set_phase`), ``detail`` saying of what; a change is an event
    of its record. A run that has ended stays as it ended."""
    with _STATUS:
        run = _latest(name)
        if run is None or run.outcome:
            return
        progress = status(name)
        now = time.time()
        changed = (run.phase, progress.get("detail", "")) != (phase, detail)
        since = progress.get("since", now) if run.phase == phase else now
        _write(name, "status.json", {**progress, "detail": detail, "since": since, "beat": now, **({"heard": now} if changed else {})})
        try:
            jobs.set_phase(run, phase)   # after its detail: who reads the new phase reads what it is of
        except ValueError:   # it ended meanwhile
            return
    if changed:
        append(name, "state", state=phase, detail=detail)


def end(name: str, came: str, why: str = "") -> None:
    """The latest run of agent ``name`` ends as ``came``: an outcome (`jobs.OUTCOMES`), ``why`` saying why it was not `done`, or one of `REASONS`,
    which is `failed` with that word heading ``why``. A run that never began is recorded as one that did not happen (`jobs.never_ran`), and a run
    that has ended stays as it ended."""
    outcome, reason = ("failed", f"{came}: {why}") if came in REASONS else (came, why)
    found = job(name)
    if found is None:
        return
    run = jobs.latest(found)
    try:
        if run is None:
            jobs.never_ran(found, outcome, reason)
        else:
            jobs.finish(run, outcome, reason)
    except ValueError:
        return
    append(name, "state", state=outcome, detail=reason)


def note(name: str, **fields: Any) -> None:
    """Set ``fields`` of the progress of ``name``."""
    with _STATUS:
        _write(name, "status.json", {**status(name), **fields})


def set_progress(name: str, turns: int, tool: str) -> None:
    """The turns a run has taken and the last tool it called."""
    note(name, turns=turns, tool=tool, beat=time.time())


def set_pass(name: str, kind: str, round_: int) -> None:
    """The pass that runs now, ``work``, ``review`` or ``fix``, and its round; what the pass before said of its turns and its model is dropped."""
    with _STATUS:
        progress = {key: value for key, value in status(name).items() if key not in ("turns", "tool", "now", "model")}
        _write(name, "status.json", {**progress, "pass": kind, "round": round_, "beat": time.time()})


def graded(name: str) -> dict[str, Any]:
    """The grading record of ``name``: ``run``, what was asked, served and came of it, and ``grades``, one list of entries in one shape for the
    self-check's rounds (``kind`` "self-check") and the grades others gave (``kind`` "grade"). Empty parts for a run that has none."""
    found = held(name, "grading.json")
    run, grades = found.get("run"), found.get("grades")
    return {"run": run if isinstance(run, dict) else {}, "grades": grades if isinstance(grades, list) else []}


def keep(name: str, *, run: dict[str, Any] | None = None, phase: dict[str, Any] | None = None, grade: dict[str, Any] | None = None) -> None:
    """Add to the grading record of ``name``: fields of its ``run``, one ``phase`` of it that has ended, one ``grade`` entry. Entries are only
    ever added; the runner and a grader may write at once."""
    here = _own(name)
    with lock.only_one(here / "grading.lock", timeout=60, announce=lambda _line: None):
        kept = graded(name)
        kept["run"].update(run or {})
        if phase is not None:
            kept["run"]["phases"] = [*kept["run"].get("phases", []), phase]
        if grade is not None:
            kept["grades"].append(grade)
        _write(name, "grading.json", kept)


def save_result(name: str, row: dict[str, Any]) -> None:
    _write(name, "result.json", row)


def result(name: str) -> dict[str, Any]:
    """The final text and what it cost, or ``{}`` while the agent has none."""
    return held(name, "result.json")


def finished(name: str) -> bool:
    run = _latest(name)
    return run is not None and bool(run.outcome)


def stop_why(name: str) -> str:
    """Why a stop of agent ``name`` ends its run, in the words of who asked (the reason its run ended `stopped`); `STOPPED_WHY` for a stop signal
    nobody asked through `stop`."""
    run = _latest(name)
    return run.reason if run and run.outcome == "stopped" and run.reason else STOPPED_WHY


def hide(name: str, *values: str) -> None:
    """Replace each of ``values``, a token of run ``name``, in everything this process writes of it from now on."""
    with _APPEND:
        _HIDDEN.setdefault(str(folder(name)), set()).update(value for value in values if value and len(value) >= 8)


def hidden(name: str) -> set[str]:
    """What is replaced in the record of ``name``: its hidden tokens and the credentials of this process's environment."""
    with _APPEND:
        return {*_HIDDEN.get(str(folder(name)), ()), *env_secrets(os.environ)}


def cleaned(value: object, limit: int = SHORT, secrets: Collection[str] = (), *, tail: bool = False) -> str:
    """``value`` as text that is safe to keep and show: printable, with the credentials in it replaced, and cut to ``limit`` characters (its end,
    with ``tail``)."""
    text = str(value)
    text = text[-WINDOW:] if tail else text[:WINDOW]
    text = safetext.printable(safetext.utf8(text))
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, MARK.format("token"))
    text = _RUN.sub(lambda found: f"[{len(found.group())} characters without a space left out]", text)
    text, _kinds = redact(text)
    text = _QUOTED.sub(lambda found: f'{found.group(1)}"{MARK.format("assigned-secret")}"', text)
    text = _KEY_END.sub(MARK.format("private-key"), text)   # the end of a key whose beginning the window cut off
    if tail:
        lines = text.rstrip("\n").split("\n")
        if len(lines) > LINES:
            text = "\n".join(["[earlier lines left out]", *lines[-LINES:]])
        return text if len(text) <= limit else "[cut] " + text[-limit:]
    return text if len(text) <= limit else text[:limit] + " [cut]"


def _field(key: str, value: Any, secrets: Collection[str], depth: int = 0) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) and abs(value) < 1e15 else None
    if isinstance(value, Mapping) and depth < 3:
        return {cleaned(each, 80): _field(str(each), held_, secrets, depth + 1) for each, held_ in list(value.items())[:40]}
    if isinstance(value, (list, tuple)) and depth < 3:
        return [_field(key, each, secrets, depth + 1) for each in value[:40]]
    return cleaned(value, LONG.get(key, SHORT), secrets, tail=key == "output")


def append(name: str, kind: str, **fields: Any) -> dict[str, Any]:
    """Add one event to the record of ``name``, every field cleaned and bounded; the event as written, or ``{}`` once the record is full."""
    path = folder(name) / FILE
    secrets = hidden(name)
    row = {"at": round(time.time(), 3), "kind": kind, **{key: _field(key, value, secrets) for key, value in fields.items()}}
    with _APPEND:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            size = 0
        if size >= LAST or (size >= SPARSE and kind not in KEPT):
            return {}
        if size >= FULL and any(row.get(key) for key in HEAVY):
            row.update({key: "[left out: the record is full]" for key in HEAVY if row.get(key)})
        line = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            while line:
                line = line[os.write(descriptor, line):]
        finally:
            os.close(descriptor)
    return row


@contextlib.contextmanager
def owner_lock(name: str) -> Iterator[None]:
    """Held from before the owner's message is posted until its id is kept, so no reader sees the message without its id."""
    with lock.held(folder(name) / "owner.lock"):
        yield


def owner_ids(name: str) -> frozenset[str]:
    """The board ids of the owner's messages to run ``name``; empty for a name with no record."""
    if not NAME.fullmatch(name) or not folder(name).is_dir():
        return frozenset()
    with owner_lock(name):
        return frozenset(str(each) for each in held(name, OWNED).get("ids", ()))


def read(name: str, after: int = 0) -> tuple[list[dict[str, Any]], int, bool]:
    """The events of ``name`` from byte ``after`` on, at most a page of them, as ``(events, where the next read starts, whether more is there
    now)``. A line still being written is left for the next read; one that is no JSON object is passed over."""
    if not NAME.fullmatch(name):
        return [], 0, False
    try:
        with (folder(name) / FILE).open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            start = after if 0 <= after <= size else 0
            source.seek(start)
            chunk = source.read(PAGE_BYTES)
    except FileNotFoundError:
        return [], 0, False
    found: list[dict[str, Any]] = []
    used = 0
    for line in chunk.split(b"\n")[:-1]:
        if len(found) >= PAGE_EVENTS:
            break
        used += len(line) + 1
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            found.append(row)
    return found, start + used, bool(used) and start + used < size


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0.0


def every(name: str) -> list[dict[str, Any]]:
    """All the events of ``name``, oldest first."""
    found: list[dict[str, Any]] = []
    after, more = 0, True
    while more:
        page, after, more = read(name, after)
        found += page
    return found


def continuations(name: str) -> list[str]:
    """The runs that continue the work of agent ``name`` (`start --continue`), in its worktree and on its branch."""
    return [each for each in names() if (other := load(each)) and other.continues == name]


def state_of(name: str) -> tuple[str, str]:
    """``(state, detail)`` of ``name``: a run that goes on is in its phase (``starting`` before it says one) and ``detail`` says of what, one that
    ended is its outcome and why. A run `stop` is ending (`runner`) goes on until it has left its result or its process is gone. A process that
    is gone with no end of its own written is a failure, said so."""
    run = _latest(name)
    if run and run.outcome and not runner(name):
        if run.outcome != "failed" or not run.pid or result(name):
            return run.outcome, run.reason
    elif alive(name):
        return (run.phase if run else "") or "starting", str(status(name).get("detail") or "")
    return "failed", f"the process ended without a result; its log is {folder(name) / 'log'}"


def ended_as(name: str) -> str:
    """How the run of ``name`` stands in one word: the state of `state_of`, or the one of `REASONS` that heads why it failed."""
    return _word(*state_of(name))


def _word(state: str, detail: str) -> str:
    head = detail.partition(":")[0]
    return head if state == "failed" and head in REASONS else state


def span(seconds: float) -> str:
    """``seconds`` as 40s, 4m 2s or 1h 3m."""
    whole = max(int(seconds), 0)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60}s"
    return f"{whole // 3600}h {whole % 3600 // 60}m"


def _with_model(held: object) -> str:
    """What the model server is doing with a run's request, from the counts its status keeps (`agent_job_recorder.Pass.beat`): waiting for a slot,
    reading the prompt (out of about as many tokens as the conversation had) or generating, and whether for a compaction."""
    held = held if isinstance(held, dict) else {}
    read, cached, written, of = (int(_number(held.get(key))) for key in ("read", "cached", "written", "of"))
    if held.get("waiting"):
        return "waiting for the model server's slot"
    head = "compacting the conversation, " if held.get("compacting") else ""
    if written:
        return f"{head}generating: {written:,} tokens written"
    if read:
        far = f" of about {of:,} tokens ({100 * read // of}%)" if of >= read else " tokens so far"
        return f"{head}reading its prompt: {read:,}{far}" + (f", {cached:,} of them from the server's cache" if cached else "")
    return f"{head}model generating or queued"


def doing(state: str, status: Mapping[str, Any], now: float) -> str:
    """One clause: what a run in ``state`` with ``status`` is doing at ``now`` and for how long, or how long ago it ended."""
    since = _number(status.get("since")) or _number(status.get("beat")) or now
    if state not in LIVE:
        return f"ended {span(now - since)} ago"
    if state == "asking":
        return f"waiting for the lead's answer for {span(now - since)}"
    if state == "queued":
        return f"waiting behind other agents for {span(now - since)}"
    if state in ("starting", "loading"):
        what = "starting" if state == "starting" else "waiting for the model"
        return f"{what} for {span(now - since)}"
    activity = status.get("now") if isinstance(status.get("now"), dict) else {}
    began = _number(activity.get("since")) or since
    kind = str(activity.get("doing") or "")
    what = " ".join(cleaned(activity.get("what") or "", 90).split())
    said = {"tool": f"running {what or 'a tool'}", "model": _with_model(status.get("model")), "lead": "waiting for the lead's answer",
            "idle": "waiting between steps"}.get(kind, "working")
    heard = _number(status.get("heard"))
    quiet = f" (last event {span(now - heard)} ago)" if heard and now - heard >= 10 else ""
    return f"{said} for {span(now - began)}{quiet}"


def counts(row: Mapping[str, Any]) -> str:
    """The counts of one test run: passed, failed and, when there are any, errors and skipped."""
    found = [f"{row[key]} {key}" for key in ("passed", "failed", "errors", "skipped")
             if isinstance(row.get(key), int) and (row[key] or key in ("passed", "failed"))]
    if found:
        return ", ".join(found)
    return "ended well, with no counts" if row.get("ok") else f"failed with no counts (exit {row.get('exit')})"


def shown(name: str, state: str, now: float) -> str:
    """`doing` of the run of ``name`` as it is: since it ended, else since its phase began, else since the run did."""
    progress, run = status(name), _latest(name)
    if state not in LIVE and run and run.ended:
        progress = {**progress, "since": jobs.epoch(run.ended)}
    elif run and run.started:
        progress = {"since": jobs.epoch(run.started), **progress}
    return doing(state, progress, now)


def tested(row: Mapping[str, Any] | None, now: float) -> str:
    """How the last test run went and how long ago, as one clause; empty when there was none."""
    if not row:
        return ""
    setup = " (looks like setup)" if row.get("setup") else ""
    return f"last test run {span(now - _number(row.get('at')))} ago: {counts(row)}{setup}"


def execution_identity(name: str, record: Mapping[str, Any]) -> dict[str, str]:
    """The requested model separately from the model actually leased and the executor recorded for this run."""
    native = record.get("native")
    execution = held(name, "grading.json").get("run", {})
    served = execution.get("served", {}) if isinstance(execution, dict) else {}
    served = served if isinstance(served, dict) else {}
    actual_model = served.get("alias") or Path(str(served.get("file") or "")).name
    harness = (execution.get("harness") if isinstance(execution, dict) else "") or (
        native[1] if isinstance(native, list) and len(native) == 3 else "")
    return {"model": cleaned(actual_model, 120), "requested_model": cleaned(Path(str(record.get("model") or "")).name, 120),
            "harness": cleaned(harness, 80)}


def view(name: str, now: float | None = None, *, whole: bool = True) -> dict[str, Any]:
    """What a page shows of run ``name`` now: what was asked, its state, what it is doing, its last test run, what it spent and, with ``whole``
    (one run, not a row of a list), the final answer; ``{}`` for a name with no record."""
    record = held(name, RECORD)
    if not record:
        return {}
    now = time.time() if now is None else now
    progress, came = status(name), result(name)
    state, detail = state_of(name)
    started = _number(record.get("started")) or now
    run = _latest(name)
    ended = 0.0 if state in LIVE else jobs.epoch(run.ended) if run and run.ended else _number(progress.get("beat"))
    test = progress.get("tests") if isinstance(progress.get("tests"), dict) else None
    spent = progress.get("spent") if isinstance(progress.get("spent"), dict) else {}
    return {"name": name, "state": _word(state, detail), "detail": cleaned(detail, 1000), "lead": cleaned(record.get("lead", ""), 80),
            **execution_identity(name, record), "task": cleaned(record.get("task", ""), 2000),
            "edit": bool(record.get("edit")), "tier": cleaned(record.get("permissions", ""), 40), "branch": cleaned(record.get("branch", ""), 120),
            "started": started, "ended": ended or None, "seconds": round((ended or now) - started, 1),
            "live": state in LIVE, "doing": shown(name, state, now), "turns": progress.get("turns"),
            "heard": _number(progress.get("heard")) or None,
            "tests": test, "tests_said": tested(test, now), "spent": {key: spent[key] for key in spent if isinstance(spent[key], (int, float))},
            "notices": progress.get("notices") or 0,
            "answer": cleaned(came.get("text") or came.get("error") or "", 20000) if whole and came else ""}


def runs(most: int = 100) -> list[dict[str, Any]]:
    """The `view` of the newest ``most`` runs, newest first."""
    now = time.time()
    return [view(name, now, whole=False) for name in reversed(names()[-most:])]
