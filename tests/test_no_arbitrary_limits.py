"""The owner's order (2026-12-06): "NO MORE ARBITRARY TURN LIMITS, YOU HAVE WASTED SO MUCH GPU TIME". A run of a local model ends when it is done, asks, is
stopped, or makes no progress (`Circles`); no count of turns, steps or time ends it, and no number of tokens of ours sends its work
back: a job is sized by the window the job model is served in. What remains is a limit a lead names itself (`--review-rounds`, `--resumes`), which has
no default, and the rows of docs/limits.md. Nothing here runs a model."""

from __future__ import annotations

import ast
import dataclasses
import re
from pathlib import Path

import pytest
from schedule_kit import sequence

from poolhouse import (
    agent_job_record,
    agent_job_review as review,
    agent_jobs as agents,
    backlog,
    backlog_keep,
    backlog_run,
    harness,
    job_cli,
    pi,
)
from poolhouse.schedule import steps

STEP = "agent-job"
"""The word of a job line that starts an agent on a model."""
REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "poolhouse"
TURN_CAP = re.compile(r"max[_-]?turns|MAX_TURNS|maxTurns|turn budget|limit of \{?[\w.]+\}? turn|reached its limit of")
"""What a cap of turns on a run looks like in the source: an option or a field of that name, a message that a limit of turns ended a run."""
RUNNER = [*SRC.glob("agent_*.py"), *SRC.glob("backlog*.py"), *SRC.glob("schedule/*.py"), SRC / "pi.py", SRC / "coding.py",
          SRC / "workspace" / "coding_turns.py"]
"""The files that start, run, resume and end a local-model run. (A cap a person names for their own conversation, `--max-rounds` of the local loop,
is not here: it has no default and the person set it.)"""


@pytest.mark.parametrize("parse", [
    lambda words: job_cli.COMMANDS.parser().parse_args(["start", "--task", "t", *words]),
    lambda words: job_cli.COMMANDS.parser().parse_args(["warm", *words]),
    lambda words: pi.parser().parse_args(words),
    lambda words: harness.parser().parse_args(["prompt", "--model", "m", *words]),
], ids=["start", "warm", "pi", "agent-ask"])
def test_no_command_that_runs_a_local_model_takes_a_count_of_turns(parse):
    parse([])
    with pytest.raises(SystemExit):
        parse(["--max-turns", "3"])


def test_a_scheduled_agent_step_takes_no_count_of_turns_and_no_time_unless_its_line_names_one(tmp_path):
    [plain] = steps.parse(sequence(f"{STEP} --model m --task do-it"), base=tmp_path)
    assert "max_turns" not in plain[STEP] and plain[STEP]["hours"] is None
    with pytest.raises(ValueError, match="max-turns"):
        steps.parse(sequence(f"{STEP} --model m --task do-it --max-turns 3"), base=tmp_path)
    [named] = steps.parse(sequence(f"{STEP} --model m --task do-it --hours 2"), base=tmp_path)
    assert named[STEP]["hours"] == 2


def test_a_run_has_no_field_for_a_count_of_turns_and_the_limits_a_lead_names_have_no_default():
    for kind in (agent_job_record.AgentJob, review.Pass):
        assert not [each.name for each in dataclasses.fields(kind) if "turn" in each.name], kind
    started = job_cli.COMMANDS.parser().parse_args(["start", "--task", "t"])
    assert started.review_rounds is None and started.resumes is None, "rounds and attempts go on while they make progress"
    assert agent_job_record.AgentJob.__dataclass_fields__["resumes"].default == 0 and not hasattr(started, "max_turns")


def test_no_file_that_runs_a_local_model_holds_a_cap_of_turns():
    found = [f"{path.relative_to(REPO)}:{number}: {line.strip()}" for path in RUNNER for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if TURN_CAP.search(line) and not line.lstrip().startswith(("#", '"""'))]
    assert not found, "a count of turns ends no run (docs/limits.md):\n" + "\n".join(found)


def test_no_token_cap_of_ours_sends_a_jobs_work_back_and_a_job_is_sized_by_the_served_window():
    assert not [name for name in ("CAP", "COMPACTS_AT") if hasattr(backlog, name)] and not hasattr(backlog_run, "OVERSIZE")
    text = "\n".join(path.read_text(encoding="utf-8") for path in (SRC / "backlog.py", SRC / "backlog_run.py", SRC / "backlog_cli.py"))
    assert not re.search(r"\b110_000\b|\b222_8\d\d\b|split the job|oversize", text), "a number of tokens of ours that is no model's window"
    served = backlog_keep.window()
    assert served >= 1_048_576 and backlog.most(served) == backlog.compacts_at(served) // 2 > 110_000


NUMBERS = re.compile(r"TURN|STEP|HOUR|ROUND|ATTEMPT|RETR|DEADLINE")
"""What a module constant that bounds how long or how far a run goes is named."""
STATED = {"STEP_WAIT_S": "a schedule's wait for the device between steps, not a step that runs",
          "TASK_HOURS": "the daily health check's own named time"}
"""The module constants of the files that run, schedule or keep a run that are named like a bound of turns, steps, hours, rounds or attempts, with
why each stands; each is a row of docs/limits.md. A new one is a decision: it is added here and there, with its reason, or it is not made."""
KEPT = ("PUSH_S", "AGAIN_S", "FILE_BYTES", "RUN_BYTES")
"""The bounds of what a run leaves behind (its push and its commit), which docs/limits.md also names."""


def _number(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.BinOp):
        return _number(node.left) and _number(node.right)
    return isinstance(node, ast.UnaryOp) and _number(node.operand)


def test_no_module_that_runs_schedules_or_keeps_a_run_defines_a_number_that_ends_it_but_the_stated_ones():
    found = {}
    for path in (*RUNNER, SRC / "keeping.py", SRC / "lead_bridge.py", SRC / "opencode.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and _number(node.value) \
                    and NUMBERS.search(node.targets[0].id):
                found[node.targets[0].id] = f"{path.relative_to(REPO)}"
    assert set(found) <= set(STATED), {name: where for name, where in found.items() if name not in STATED}
    limits = (REPO / "docs" / "limits.md").read_text(encoding="utf-8")
    assert not [name for name in (*STATED, *KEPT) if f"`{name}`" not in limits], "each of them is a row of docs/limits.md, with its reason"


DEFAULTS = {("keep", "rounds"): "0 means until it is stopped: the looks of the runner that keeps the backlog runner and the schedule running, which no run ends"}
"""The numeric defaults of a parameter of a function of the same modules that is named like a bound; each is a row of docs/limits.md."""


def test_no_function_of_those_modules_takes_a_number_that_ends_a_run_as_the_default_of_a_parameter_but_the_stated_ones():
    found = {}
    for path in (*RUNNER, SRC / "keeping.py", SRC / "lead_bridge.py", SRC / "opencode.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                args = node.args
                positional = args.posonlyargs + args.args
                given = [*zip(positional[len(positional) - len(args.defaults):], args.defaults, strict=True),
                         *((each, default) for each, default in zip(args.kwonlyargs, args.kw_defaults, strict=True) if default is not None)]
                for each, default in given:
                    if _number(default) and NUMBERS.search(each.arg.upper()):
                        found[(node.name, each.arg)] = str(path.relative_to(REPO))
    assert set(found) <= set(DEFAULTS), {key: where for key, where in found.items() if key not in DEFAULTS}
    limits = (REPO / "docs" / "limits.md").read_text(encoding="utf-8")
    assert not [name for name, _ in DEFAULTS if f"`{name}`" not in limits], "each of them is a row of docs/limits.md, with its reason"
