"""The Studio's runs as jobs of kind `studio`: the one job record, its runs, and each node's execution as a step of a run.

A Studio run (one submission of a workflow) is a `poolhouse.jobs.Job` under a store beside the Studio's database (as the setup's is,
`fleet.setup_records`). Each execution of it is a `Run`, a new one when it is resumed; each node that executes is a `Step` of the run it
began in (`done`, `failed`, `failed` with an interruption as its reason, or `stopped` for cancelled). A node not yet executed, blocked or
skipped has no step and keeps its state. What only a Studio run has (who submitted it, the graph, the outputs of its nodes) is in
``studio.json``; nothing in it says where a run or a node stands. A stop between two writes loses nothing: a new run's job is written
last, a change writes ``studio.json`` before the run, and the marker of an active run is written first and removed last (`tracked`)."""

from __future__ import annotations

import copy
import shutil
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from poolhouse import jobs as runner
from poolhouse.files import read_json, versioned, write_json

KIND = "studio"
EXTRA = "studio.json"
INTERRUPTION = "interruption: "
ACTIVE = frozenset({"queued", "running", "interrupted"})
IDLE = frozenset({"pending", "blocked", "skipped"})
RUNNING = "running"
_RUN_ENDED = {"done": ("done", ""), "failed": ("failed", ""), "cancelled": ("stopped", ""), "interrupted": ("failed", INTERRUPTION)}
_OWN = ("state", "nodes")


def _now() -> str:
    return runner.stamp(time.time())


def _step_state(step: runner.Step) -> str:
    if not step.outcome:
        return RUNNING
    if step.outcome == "failed":
        return "interrupted" if step.reason.startswith(INTERRUPTION) else "failed"
    return {"done": "done", "stopped": "cancelled"}[step.outcome]


def _run_state(run: runner.Run) -> str:
    if not run.outcome:
        return "queued" if run.phase == "queued" else RUNNING
    if run.outcome == "failed":
        return "interrupted" if run.reason.startswith(INTERRUPTION) else "failed"
    return {"done": "done", "stopped": "cancelled"}[run.outcome]


class RunRecords:
    """The Studio runs under ``store``."""

    def __init__(self, store: Path | str) -> None:
        self.store = Path(store)

    def _folder(self, ident: str) -> Path:
        return self.store / ident

    def _marker(self, ident: str) -> Path:
        return self.store / ".active" / ident

    def _job(self, ident: str) -> runner.Job | None:
        try:
            job = runner.load(ident, home=self.store)
        except FileNotFoundError:
            return None
        return job if job.kind == KIND else None

    def _extra(self, ident: str) -> dict[str, Any] | None:
        found = read_json(self._folder(ident) / EXTRA, None)
        return found if isinstance(found, dict) else None

    def exists(self, ident: str) -> bool:
        return self._job(ident) is not None

    def submission(self, ident: str) -> str:
        """What the run ``ident`` was submitted under (the digest that tells a retry of it from a different submission), or empty."""
        return str((self._extra(ident) or {}).get("submission") or "")

    def scope(self, ident: str) -> str | None:
        """The scope of run ``ident`` without reading its states, or None when there is no such run."""
        extra = self._extra(ident) if self._job(ident) else None
        return None if extra is None else str(extra.get("scope"))

    def ids(self) -> list[str]:
        """Every run, oldest first."""
        return [job.id for job in runner.listed(home=self.store) if job.kind == KIND]

    def get(self, ident: str) -> dict[str, Any] | None:
        job = self._job(ident)
        extra = self._extra(ident)
        every = runner.runs(job) if job else []
        if job is None or extra is None or not every:
            return None
        return self._row(extra, every)

    def _row(self, extra: dict[str, Any], every: list[runner.Run]) -> dict[str, Any]:
        latest = {}
        for run in every:
            for step in run.steps:
                latest[step.name] = step
        nodes = {}
        for ident, node in extra["nodes"].items():
            kept = dict(node)
            if "state" not in kept:
                step = latest.get(ident)
                kept = {"state": _step_state(step) if step else "pending", **kept}
            nodes[ident] = kept
        found = {key: value for key, value in extra.items() if key not in {"version", "submission", *_OWN}}
        return {**found, "state": _run_state(every[-1]), "nodes": nodes}

    def save(self, row: dict[str, Any], *, submission: str = "") -> dict[str, Any]:
        """Write ``row`` as it is (a new run when it has none, a new execution of it when it is resumed) and return what is kept."""
        state = row.get("state")
        if state not in {*_RUN_ENDED, "queued", RUNNING}:
            raise ValueError(f"{state!r} is not a state of a Studio run")
        ident = str(row["id"])
        job = self._job(ident)
        fresh = job is None
        if job is None:
            job = runner.Job(kind=KIND, id=ident, name=str(row.get("workflow_id") or ""), requester=str((row.get("principal") or {}).get("id") or ""),
                             created=runner.stamp(float(row.get("created_at") or time.time())), home=self.store)
        every = runner.runs(job) if not fresh else []
        before = list(every)
        if not every or (every[-1].outcome and state in ("queued", RUNNING)):
            number = (every[-1].number if every else 0) + 1
            every.append(runner.Run(job=ident, number=number, started=job.created if number == 1 else _now(), home=self.store))
        for node_ident, node in row["nodes"].items():
            self._execute(every, node_ident, node)
        outcome, prefix = _RUN_ENDED.get(state, ("", ""))
        current = every[-1]
        ended = (current.ended or (runner.stamp(float(row["finished_at"])) if row.get("finished_at") else _now())) if outcome else ""
        every[-1] = replace(current, ended=ended, outcome=outcome, reason=prefix + str(row.get("error") or "") if outcome else "",
                            phase="queued" if state == "queued" else "")
        active = state in ACTIVE
        if active:
            self._marker(ident).parent.mkdir(parents=True, exist_ok=True)
            self._marker(ident).touch()
        extra = {**{key: copy.deepcopy(value) for key, value in row.items() if key not in _OWN},
                 "nodes": {node_ident: {key: copy.deepcopy(value) for key, value in node.items() if key != "state" or node["state"] in IDLE}
                           for node_ident, node in row["nodes"].items()}}
        if submission or not fresh:
            extra["submission"] = submission or self.submission(ident)
        write_json(self._folder(ident) / EXTRA, versioned(extra, runner.VERSION))
        for run in every:
            if not any(run == old for old in before):
                runner.write_run(run)
        if fresh:
            runner.save(job)
        if not active:
            self._marker(ident).unlink(missing_ok=True)
        return self._row(extra, every)

    @staticmethod
    def _execute(every: list[runner.Run], ident: str, node: dict[str, Any]) -> None:
        """Make the steps say what ``node`` says: a node that is running has a step with no outcome, an ended one has a step with its
        outcome, and one that is not executing (pending, blocked or skipped) has none open."""
        state = node["state"]
        where = next(((index, position) for index in range(len(every) - 1, -1, -1)
                      for position in range(len(every[index].steps) - 1, -1, -1) if every[index].steps[position].name == ident), None)
        step = every[where[0]].steps[where[1]] if where else None
        now = _now()
        if state in IDLE:
            if step is not None and not step.outcome:
                every[where[0]] = RunRecords._set(every[where[0]], where[1], replace(step, ended=now, outcome="stopped", reason=state))
            return
        if state == RUNNING:
            if step is None or step.outcome:
                every[-1] = replace(every[-1], steps=(*every[-1].steps, runner.Step(name=ident, started=now)))
            return
        outcome, prefix = _RUN_ENDED[state]
        reason = prefix + str(node.get("error") or node.get("reason") or "")
        if step is None:
            every[-1] = replace(every[-1], steps=(*every[-1].steps, runner.Step(name=ident, started=now, ended=now, outcome=outcome, reason=reason)))
        elif not step.outcome:
            every[where[0]] = RunRecords._set(every[where[0]], where[1], replace(step, ended=now, outcome=outcome, reason=reason))
        elif _step_state(step) != state:
            every[where[0]] = RunRecords._set(every[where[0]], where[1], replace(step, ended=step.ended or now, outcome=outcome, reason=reason))

    @staticmethod
    def _set(run: runner.Run, position: int, step: runner.Step) -> runner.Run:
        return replace(run, steps=(*run.steps[:position], step, *run.steps[position + 1:]))

    def tracked(self) -> list[dict[str, Any]]:
        """The runs that are not over (queued, running or interrupted), found through the markers of the active ones and not through
        every run there has been; a marker of a run that is over is removed."""
        folder = self.store / ".active"
        found = []
        for marker in sorted(folder.iterdir()) if folder.exists() else []:
            row = self.get(marker.name)
            if row is not None and row["state"] in ACTIVE:
                found.append(row)
            elif row is not None or not self.exists(marker.name):
                marker.unlink(missing_ok=True)
        return found

    def remove(self, ident: str) -> None:
        self._marker(ident).unlink(missing_ok=True)
        shutil.rmtree(self._folder(ident), ignore_errors=True)
