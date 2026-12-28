"""``python -m poolhouse.bench scores``: every model that was given tasks with a verdict, compared.

A line is one model served one way on one set of tasks: the kept bench runs whose rows say passed or not, and the
agent job runs, both read as `record.Task` and `record.Facts`. A line is marked best on time, tokens or memory when
no other line of the same tasks is at least as good on the score and on that cost. A figure nobody measured is ``-``.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from poolhouse import agent_job_grade, agent_job_record, bench, home
from poolhouse.bench.efficiency import unbeaten
from poolhouse.bench.record import Facts, Task
from poolhouse.log import say
from poolhouse.sentinel.canary import wilson

__all__ = ["Line", "add_arguments", "job_server", "lines", "run"]

COSTS = ("time", "tokens", "memory")


@dataclass
class Line:
    """One model, served one way, on one set of tasks."""

    suite: str
    facts: Facts
    tasks: list[Task] = field(default_factory=list)
    walls: list[tuple[float | None, float | None]] = field(default_factory=list)
    """Of each run: its wall seconds and, for one that ran beside others, when it began."""
    best: list[str] = field(default_factory=list)

    def _said(self, name: str) -> list[float]:
        return [float(v) for t in self.tasks if (v := getattr(t, name)) is not None]

    def total(self, name: str) -> float | None:
        """The sum over every attempt, None unless each one said."""
        got = self._said(name)
        return sum(got) if got and len(got) == len(self.tasks) else None

    def median(self, name: str) -> float | None:
        got = self._said(name)
        return statistics.median(got) if got else None

    def spread(self, name: str) -> tuple[float, float, float] | None:
        """The 10th, 50th and 90th percentile."""
        got = self._said(name)
        if len(got) < 2:
            return (got[0], got[0], got[0]) if got else None
        cuts = statistics.quantiles(got, n=10, method="inclusive")
        return cuts[0], statistics.median(got), cuts[8]

    @property
    def passed(self) -> int:
        return sum(bool(t.passed) for t in self.tasks)

    @property
    def score(self) -> float:
        return self.passed / len(self.tasks)

    @property
    def wall_s(self) -> float | None:
        """The wall time the runs covered: overlapping runs count once. None when a run did not keep it."""
        if not self.walls or any(wall is None for wall, _at in self.walls):
            return None
        total = sum(wall for wall, at in self.walls if at is None and wall is not None)
        end = 0.0
        for at, wall in sorted((at, wall) for wall, at in self.walls if at is not None and wall is not None):
            total += max(0.0, at + wall - max(at, end))
            end = max(end, at + wall)
        return total

    @property
    def passed_per_hour(self) -> float | None:
        wall = self.wall_s
        return self.passed * 3600 / wall if wall else None

    def public(self) -> dict[str, Any]:
        low, high = wilson(self.passed, len(self.tasks), z=1.959964)
        return {"suite": self.suite, **asdict(self.facts), "wall_s": self.wall_s,
                "tasks": len({t.task for t in self.tasks}), "attempts": len(self.tasks), "passed": self.passed,
                "score": self.score, "interval": [low, high], "median_wall_s": self.median("wall_s"),
                "median_model_s": self.median("model_s"), "median_ttft_s": self.median("ttft_s"),
                **{f"total_{name}": self.total(name) for name in
                   ("output_tokens", "reasoning_tokens", "prompt_tokens", "cached_tokens", "turns", "tool_calls",
                    "failed_tool_calls", "draft_n", "draft_n_accepted")},
                "prefill_tps": self.median("prefill_tps"), "decode_tps_p10_p50_p90": self.spread("decode_tps"),
                "errors": sorted(t.error for t in self.tasks if t.error), "passed_per_hour": self.passed_per_hour,
                "energy_j": None, "best": self.best}


def _line(found: dict[tuple[Any, ...], Line], suite: str, facts: Facts) -> Line:
    key = (suite, facts.file or facts.model, facts.quant, facts.thinking, facts.parallel, facts.context_per_slot,
           facts.drafting)
    line = found.setdefault(key, Line(suite, facts))
    line.facts = facts
    return line


def lines(runs: Iterable[Mapping[str, Any]], jobs: Iterable[tuple[Mapping[str, Any], Mapping[str, Any]]] = ()) -> list[Line]:
    """The kept ``runs`` and the ``jobs``, each ``(task row, server record)``, as lines with their marks."""
    found: dict[tuple[Any, ...], Line] = {}
    for one in sorted(runs, key=lambda r: str(r.get("at") or "")):
        server = one.get("server") or {}
        rows = [r for r in one.get("rows") or () if r.get("passed") is not None]
        if not rows or server.get("route") == "single":      # the noise floor's second asking is no new measurement
            continue
        settings = server.get("settings") or {}
        suite = f"{one.get('kind') or one.get('workload') or 'ask'}:{str(settings.get('items') or '')[:8]}"
        line = _line(found, suite, Facts.of(server))
        line.tasks += [Task.of(r) for r in rows]
        line.walls.append((line.facts.wall_s, None))
    for row, server in jobs:
        if row.get("passed") is None:
            continue
        line = _line(found, f"job:{server.get('kind') or ''}", Facts.of(server))
        line.tasks.append(Task.of(row))
        line.walls.append((row.get("seconds"), server.get("started")))
    out = list(found.values())
    for suite in {line.suite for line in out}:
        _mark([line for line in out if line.suite == suite])
    return sorted(out, key=lambda line: (line.suite, -line.score, line.median("wall_s") or 0))


def _mark(same: Sequence[Line]) -> None:
    """Mark the unbeaten lines of one set of tasks, cost by cost. Memory is compared measured, else predicted,
    and only between lines that have the same one."""
    memory = next((name for name in ("measured_peak_bytes", "predicted_peak_bytes")
                   if all(getattr(line.facts, name) is not None for line in same)), "")
    costs = {"time": [line.median("wall_s") for line in same],
             "tokens": [None if (t := line.total("output_tokens")) is None else t / len(line.tasks) for line in same],
             "memory": [getattr(line.facts, memory) if memory else None for line in same]}
    for name, values in costs.items():
        for n in unbeaten({n: (line.score, value) for n, (line, value) in enumerate(zip(same, values, strict=True))
                           if value is not None}):
            same[n].best.append(name)


def _jobs() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Every agent job run of this machine as `lines` takes them."""
    out = []
    for name in agent_job_record.names():
        held = agent_job_grade.record(name)
        held["run"].setdefault("state", agent_job_record.ended_as(name))
        if held["run"].get("kind") != "warm":
            out.append((agent_job_grade.task_row(held), job_server(held)))
    return out


def job_server(held: Mapping[str, Any]) -> dict[str, Any]:
    """An agent job's grading record as a run's ``server`` record, so `record.Facts` reads it."""
    ran = held["run"]
    served = ran.get("served") or {}
    settings = served.get("settings") or {}
    return {"model": Path(str(served.get("file") or ran.get("model") or "")).name, "flags": settings,
            "weights_bytes": ran.get("file_bytes"), "slot_context": settings.get("slot_context"),
            "parallel": settings.get("slots"), "draft_model": Path(str(settings.get("draft") or "")).name,
            "engine": settings.get("engine"), "harness": ran.get("harness"),
            "harness_version": ran.get("harness_version"), "kind": ran.get("kind"), "started": ran.get("started")}


def _shown(value: float | None, fmt: str = ".0f", scale: float = 1.0) -> str:
    return "-" if value is None else format(value / scale, fmt)


def _table(found: Sequence[Line]) -> None:
    head = (f"{'model':34} {'quant':10} {'think':5} {'par':>3} {'passed':>7} {'95%':>9} {'s/task':>7} {'busy s':>7} "
            f"{'out tok':>9} {'reason':>8} {'prompt':>9} {'cached':>9} {'tok/s p10/50/90':>16} {'pass/h':>6} "
            f"{'GB meas/pred':>12}  best")
    suite = ""
    for line in found:
        if line.suite != suite:
            suite = line.suite
            say(f"\n{suite}\n{head}")
        f = line.facts
        low, high = wilson(line.passed, len(line.tasks), z=1.959964)
        speed = line.spread("decode_tps")
        say(f"{(f.file or f.model)[:34]:34} {(f.quant or '-')[:10]:10} {(f.thinking or '-')[:5]:5} "
            f"{_shown(f.parallel):>3} {f'{line.passed}/{len(line.tasks)}':>7} {f'{100 * low:.0f}-{100 * high:.0f}%':>9} "
            f"{_shown(line.median('wall_s'), '.1f'):>7} {_shown(line.median('model_s'), '.1f'):>7} "
            f"{_shown(line.total('output_tokens')):>9} {_shown(line.total('reasoning_tokens')):>8} "
            f"{_shown(line.total('prompt_tokens')):>9} {_shown(line.total('cached_tokens')):>9} "
            f"{'/'.join(f'{v:.0f}' for v in speed) if speed else '-':>16} {_shown(line.passed_per_hour):>6} "
            f"{_shown(f.measured_peak_bytes, '.1f', 2**30) + '/' + _shown(f.predicted_peak_bytes, '.1f', 2**30):>12}"
            f"  {','.join(line.best) or '-'}")


def add_arguments(sub: Any) -> argparse.ArgumentParser:
    one = sub.add_parser("scores", allow_abbrev=False,
                         help="every model given tasks with a verdict: score, time, tokens, memory, and which are "
                              "best; bench runs and agent job runs")
    one.add_argument("--kept", default=str(bench.home_dir() / "runs.ladybug"),
                     help="where the runs are kept (default: %(default)s)")
    one.add_argument("--no-jobs", action="store_true", help="leave the agent job runs out")
    one.add_argument("--json", action="store_true", help="every figure of each line, as JSON")
    return one


def run(args: Any) -> int:
    kept = bench.runs(args.kept) if home.expand(args.kept).exists() else []
    found = lines(kept, [] if args.no_jobs else _jobs())
    if args.json:
        say(json.dumps([line.public() for line in found], indent=1))
    elif not found:
        say("no run with a verdict is kept yet")
    else:
        _table(found)
        say("\nbest: no line of the same tasks scores at least as well at no more time, output tokens or memory. "
            "GB measured is the server's resident memory, which leaves out mapped weights it has not touched. "
            "Energy is not measured: macOS's powermetrics needs administrator rights.")
    return 0
