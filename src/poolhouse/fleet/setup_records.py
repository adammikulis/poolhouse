"""The setup's jobs as jobs of kind `setup`: the one job record, one run, and the stages as the run's steps.

A setup (an installation, or the first-run preparation) is a `poolhouse.jobs.Job` of kind ``setup`` under ``<root>/setup`` (a store of
its own, as the daemon's is, so that one runner never reads the other's jobs). Its single `Run` says where the setup stands: waiting
for an operation, queued, going (``installing``) or ended; `done`, `stopped` or `failed`, and a failed one that broke off (its process went away
before it ended) says so as its reason, which a row reads back as ``broke``. The process that owns it is the run's ``pid`` and ``process_started``; each stage it
reaches is a step of the run. What only a setup has (its request and who made it, its note, error and result, its progress, the
cancellation asked for, the serving receipt and the probes) is kept in ``setup.json`` beside the job, and nothing in it says where the
setup stands.

`Records` turns a setup's row (the dict the routes and the preparation read) into those files and back; it holds no lock: the caller
holds the setup's lock for the whole of a read and a change.
"""

from __future__ import annotations

import shutil
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from poolhouse import jobs as runner
from poolhouse.files import read_json, versioned, write_json

KIND = "setup"
EXTRA = "setup.json"
INTERRUPTION = "interruption: "
STATES = ("queued", "waiting", "installing", "done", "failed", "stopped")
Snapshot = dict[str, bytes]

_OPEN = {"queued": "queued", "waiting": "waiting", "installing": ""}
_ENDED = {"done": ("done", ""), "failed": ("failed", ""), "stopped": ("stopped", "")}
_OWN = ("id", "kind", "state", "created", "pid", "born", "stage", "broke")


class Records:
    """The setups under ``<root>/setup``."""

    def __init__(self, root: Path | str, *, preparation: str) -> None:
        self.store = Path(root) / "setup"
        self.preparation = preparation

    def exists(self) -> bool:
        return self.store.exists()

    def _folder(self, ident: str) -> Path:
        return self.store / ident

    def all(self) -> list[dict[str, Any]]:
        """Every setup, oldest first."""
        rows = [row for job in runner.listed(home=self.store) if job.kind == KIND and (row := self._row(job))]
        return sorted(rows, key=lambda row: row["created"])

    def get(self, ident: str) -> dict[str, Any] | None:
        try:
            job = runner.load(ident, home=self.store)
        except FileNotFoundError:
            return None
        return self._row(job) if job.kind == KIND else None

    def _row(self, job: runner.Job) -> dict[str, Any] | None:
        extra = read_json(self._folder(job.id) / EXTRA, None)
        run = runner.latest(job)
        if not isinstance(extra, dict) or run is None:
            return None
        if not run.outcome:
            state = {"queued": "queued", "waiting": "waiting"}.get(run.phase, "installing")
        else:
            state = run.outcome
        row = {**{key: value for key, value in extra.items() if key != "version"}, "id": job.id, "kind": job.name, "state": state,
               "created": runner.epoch(job.created), "pid": run.pid, "born": run.process_started,
               "broke": run.outcome == "failed" and run.reason.startswith(INTERRUPTION)}
        if job.name == self.preparation:
            row["stage"] = run.steps[-1].name if run.steps else ""
        return row

    def save(self, row: dict[str, Any]) -> None:
        """Write ``row`` as it is: a new job when it has none, and its run and its stage's step."""
        state = row.get("state")
        if state not in STATES:
            raise ValueError(f"{state!r} is not a state of a setup")
        ident = str(row["id"])
        try:
            job = runner.load(ident, home=self.store)
        except FileNotFoundError:
            job = runner.save(runner.Job(kind=KIND, name=str(row["kind"]), id=ident, created=runner.stamp(float(row["created"])), home=self.store))
        last = runner.latest(job)
        now = runner.stamp(time.time())
        started = last.started if last else runner.stamp(float(row["created"]))
        steps = last.steps if last else ()
        stage = str(row.get("stage") or "")
        if stage and (not steps or steps[-1].name != stage):
            steps = (*(step if step.outcome else replace(step, ended=now, outcome="done") for step in steps), runner.Step(name=stage, started=now))
        outcome, _ = _ENDED.get(state, ("", ""))
        prefix = INTERRUPTION if outcome == "failed" and row.get("broke") else ""
        reason = prefix + (str(row.get("note") or "") if prefix else "")
        if outcome:
            steps = tuple(step if step.outcome else replace(step, ended=now, outcome=outcome, reason=reason) for step in steps)
        # What only a setup has goes first: a stop between the two writes leaves the run where it was (a setup not yet ended), never an
        # ended run without its result or its error.
        write_json(self._folder(ident) / EXTRA, versioned({key: value for key, value in row.items() if key not in _OWN}, runner.VERSION))
        runner.write_run(runner.Run(job=ident, number=1, started=started, ended=(last.ended if last and last.outcome else now) if outcome else "",
                                    outcome=outcome, reason=reason, pid=int(row.get("pid") or 0), process_started=float(row.get("born") or 0),
                                    steps=steps, phase=_OPEN.get(state, ""), home=self.store))

    def remove(self, ident: str) -> None:
        shutil.rmtree(self._folder(ident), ignore_errors=True)

    def snapshot(self, ident: str) -> Snapshot | None:
        """The files of setup ``ident`` as they are, or None when it has none: what `restore` puts back."""
        folder = self._folder(ident)
        if not folder.exists():
            return None
        return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file() and path.suffix == ".json"}

    def restore(self, ident: str, found: Snapshot | None) -> None:
        self.remove(ident)
        for name, data in (found or {}).items():
            path = self._folder(ident) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
