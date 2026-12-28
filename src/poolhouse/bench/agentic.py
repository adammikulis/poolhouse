"""``python -m poolhouse.bench agentic``: real tasks from this repository's merged history, done by our own agent.

A task is a base commit, the text the agent is given, and the tests that fail there and pass with the merged fix.
``check`` proves that of every task and loads nothing. ``run`` gives each task to ``poolhouse job start --edit`` in a
repository that holds the base commit and nothing later, ``--parallel`` at a time, and grades what the agent committed
by the fix's tests, which it never saw. Passed per hour is passed over the wall time of the whole run.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import (
    agent_job_candidate,
    agent_job_grade,
    agent_job_record,
    bench,
    home,
    runtime_git,
)
from poolhouse.bench.keep import save
from poolhouse.bench.scoreboard import job_server
from poolhouse.files import sha256_file
from poolhouse.log import say, warn

__all__ = ["Task", "add_arguments", "check", "load", "run", "tree"]

KIND = "agentic-tasks"
ROOT = Path(__file__).resolve().parents[3]
TASKS = ROOT / "docs/experiments/agentic-tasks.json"
STARTED = re.compile(r"^started (\S+) \(pid ", re.MULTILINE)
LOOK_S = 5.0


@dataclass(frozen=True)
class Task:
    """One merged change to do again."""

    id: str
    base: str
    fix: str
    prompt: str
    tests: tuple[str, ...]


def load(path: str | Path) -> list[Task]:
    found = [Task(str(one["id"]), str(one["base"]), str(one["fix"]), str(one["prompt"]), tuple(one["tests"]))
             for one in json.loads(home.expand(path).read_text(encoding="utf-8"))["tasks"]]
    if len({task.id for task in found}) != len(found):
        raise ValueError(f"two tasks of {path} share an id")
    return found


def tree(repo: str | Path, commit: str, into: Path) -> Path:
    """A repository at ``into`` holding ``commit`` of ``repo`` and no history of it, so no later change can be read."""
    into.mkdir(parents=True)
    git = agent_job_candidate.git
    full = git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").decode().strip()
    git(into, "init", "--quiet")
    git(into, "fetch", "--quiet", "--depth", "1", Path(repo).resolve().as_uri(), full,
        env=runtime_git.environment(protocols="file"))       # between two folders of this machine
    git(into, "checkout", "--quiet", "-B", "work", "FETCH_HEAD")
    return into


def _overlay(repo: str | Path, commit: str, paths: Sequence[str], into: Path) -> None:
    """Replace ``paths`` of the folder ``into`` with what ``commit`` of ``repo`` holds there."""
    held = agent_job_candidate.git(repo, "archive", commit, "--", *paths)
    for one in paths:
        shutil.rmtree(into / one, ignore_errors=True) if (into / one).is_dir() else (into / one).unlink(missing_ok=True)
    with tarfile.open(fileobj=io.BytesIO(held)) as packed:
        packed.extractall(into, filter="data")


def _command(*words: str) -> list[str]:
    program = shutil.which("poolhouse")
    if not program:
        raise ValueError("the `poolhouse` command is not on PATH")
    return [program, *words]


def _tested(folder: Path, task: Task, repo: str | Path) -> tuple[int, str]:
    """The task's tests run in ``folder`` with every test file as the fix has it: the exit status and the output."""
    _overlay(repo, task.fix, ["tests"], folder)
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
    done = subprocess.run(_command("test", "all", *task.tests), cwd=folder, env=env, capture_output=True, text=True,
                          check=False, stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout + done.stderr


def check(task: Task, repo: str | Path, work: Path) -> str:
    """Why ``task`` measures nothing: a test that does not fail at its base or does not pass with the fix. Empty
    for a sound one."""
    status, said = _tested(tree(repo, task.base, work / "base"), task, repo)
    passing = [one for one in task.tests if f"FAILED {one}" not in said and f"ERROR {one.split('::')[0]}" not in said]
    if status == 0 or passing:
        return f"at {task.base} these do not fail: {', '.join(passing or task.tests)}"
    status, said = _tested(tree(repo, task.fix, work / "fix"), task, repo)
    return "" if status == 0 else f"at {task.fix} the tests fail:\n{said[-600:]}"


def _done(task: Task, args: argparse.Namespace, work: Path, stamp: str) -> dict[str, Any]:
    """One task given to an agent and graded: its row."""
    source = tree(args.repo, task.base, work / task.id / "repo")
    words = ["job", "start", "--task", task.prompt, "--project", str(source), "--edit", "--kind", "agentic",
             "--name", f"{task.id}-{stamp}", "--model", args.model]
    if args.no_review:
        words.append("--no-review")
    started = subprocess.run(_command(*words), capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL)
    found = STARTED.search(started.stdout)
    if not found:
        say(f"{task.id}: no agent started: {(started.stderr or started.stdout).strip()[-300:]}")
        return {"task": task.id, "passed": False, "error": "not started", "server": {}}
    name = found[1]
    say(f"{task.id}: {name}")
    while agent_job_record.state_of(name)[0] in agent_job_record.LIVE:
        time.sleep(LOOK_S)
    held = agent_job_grade.record(name)
    held["run"].setdefault("state", agent_job_record.ended_as(name))
    commit = str((agent_job_record.result(name).get("tree") or {}).get("commit") or "")
    passed = bool(commit) and _tested(tree(source, commit, work / task.id / "graded"), task, args.repo)[0] == 0
    say(f"{task.id}: {'passed' if passed else 'failed'}")
    return {**agent_job_grade.task_row(held), "task": task.id, "agent": name, "passed": passed,
            "server": job_server(held)}


def _run(args: argparse.Namespace, tasks: Sequence[Task]) -> int:
    if not args.model:
        raise ValueError("run needs --model, as `poolhouse job start` takes it")
    work = Path(tempfile.mkdtemp(prefix="poolhouse-agentic-"))
    stamp = time.strftime("%m%d%H%M%S")
    began = time.time()
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        rows = list(pool.map(lambda task: _done(task, args, work, stamp), tasks))
    wall = round(time.time() - began, 3)
    servers: list[Mapping[str, Any]] = [row.pop("server") for row in rows]
    server = {**next((one for one in servers if one), {}), "parallel": args.parallel, "wall_s": wall,
              "settings": {"items": sha256_file(home.expand(args.tasks))[:16], "parallel": args.parallel,
                           "review": not args.no_review}}
    save(args.kept, rows, kind=KIND, label=f"agentic:{Path(args.model).name}", server=server)
    passed = sum(row["passed"] for row in rows)
    say(f"{passed}/{len(rows)} passed in {wall:.0f}s at {args.parallel} at once: {passed * 3600 / wall:.1f} passed "
        f"per hour. The agents' trees are in {work}; `python -m poolhouse.bench scores` compares models.")
    return 0


def add_arguments(sub: Any) -> argparse.ArgumentParser:
    one = sub.add_parser("agentic", allow_abbrev=False,
                         help="tasks from this repository's merged history done by local agents, graded by the "
                              "tests of the fix: passed per hour")
    one.add_argument("action", choices=("check", "run"))
    one.add_argument("--tasks", default=str(TASKS), help="the task file (default: %(default)s)")
    one.add_argument("--repo", default=str(ROOT), help="the repository that holds the commits (default: %(default)s)")
    one.add_argument("--only", default="", metavar="ID,ID")
    one.add_argument("--model", default="", metavar="MODEL", help="the model the agents run on")
    one.add_argument("--parallel", type=int, default=1, metavar="N",
                     help="agents at once; more than the server's slots wait for one")
    one.add_argument("--no-review", action="store_true", help="deliver without the agent's self-check")
    one.add_argument("--kept", default=str(bench.home_dir() / "runs.ladybug"))
    return one


def run(args: Any) -> int:
    try:
        tasks = [t for t in load(args.tasks) if not args.only or t.id in args.only.split(",")]
        if args.action == "run":
            return _run(args, tasks)
        unsound = 0
        for task in tasks:
            with tempfile.TemporaryDirectory(prefix="poolhouse-agentic-") as made:
                why = check(task, args.repo, Path(made))
            unsound += bool(why)
            say(f"{task.id}: {why or f'sound: fails at {task.base}, passes at {task.fix}'}")
        return 1 if unsound else 0
    except (ValueError, OSError, KeyError) as why:
        warn(f"error: {why}")
        return 2
