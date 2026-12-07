"""The owner's order (2026-12-06): "NO MORE ARBITRARY TURN LIMITS, YOU HAVE WASTED SO MUCH GPU TIME". A run of a local model ends when it is done, asks, is
stopped, or makes no progress (`agent_task_resume.Circles`); no count of turns, steps or time ends it, and no number of tokens of ours sends its work
back: a card is sized by the window the card model is served in. What remains is a limit a lead names itself (`--review-rounds`, `--resumes`), which has
no default, and the rows of docs/limits.md. Nothing here runs a model."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from poolhouse import (
    agent_task_review,
    agent_task_store,
    agent_tasks,
    cards,
    cards_keep,
    cards_run,
    harness,
    joblines,
    pi,
)
from poolhouse.schedule import steps

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "poolhouse"
TURN_CAP = re.compile(r"max[_-]?turns|MAX_TURNS|maxTurns|turn budget|limit of \{?[\w.]+\}? turn|reached its limit of")
"""What a cap of turns on a run looks like in the source: an option or a field of that name, a message that a limit of turns ended a run."""
RUNNER = [*SRC.glob("agent_task*.py"), *SRC.glob("cards*.py"), *SRC.glob("schedule/*.py"), SRC / "pi.py", SRC / "coding.py",
          SRC / "workspace" / "coding_turns.py"]
"""The files that start, run, resume and end a local-model run. (A cap a person names for their own conversation, `--max-rounds` of the local loop,
is not here: it has no default and the person set it.)"""


@pytest.mark.parametrize("parse", [
    lambda words: agent_tasks.COMMANDS.parser().parse_args(["start", "--task", "t", *words]),
    lambda words: agent_tasks.COMMANDS.parser().parse_args(["warm", *words]),
    lambda words: pi.parser().parse_args(words),
    lambda words: harness.parser().parse_args(["prompt", "--model", "m", *words]),
], ids=["start", "warm", "pi", "agent-ask"])
def test_no_command_that_runs_a_local_model_takes_a_count_of_turns(parse):
    parse([])
    with pytest.raises(SystemExit):
        parse(["--max-turns", "3"])


def test_a_scheduled_agent_step_takes_no_count_of_turns_and_no_time_unless_its_line_names_one(tmp_path):
    [plain] = steps.parse("agent-task --model m --task do-it\n", base=tmp_path)
    assert "max_turns" not in plain["agent-task"] and plain["agent-task"]["hours"] is None
    with pytest.raises(joblines.LineError):
        steps.parse("agent-task --model m --task do-it --max-turns 3\n", base=tmp_path)
    [named] = steps.parse("agent-task --model m --task do-it --hours 2\n", base=tmp_path)
    assert named["agent-task"]["hours"] == 2


def test_a_run_has_no_field_for_a_count_of_turns_and_the_limits_a_lead_names_have_no_default():
    for kind in (agent_task_store.AgentTask, agent_task_review.Pass):
        assert not [each.name for each in dataclasses.fields(kind) if "turn" in each.name], kind
    started = agent_tasks.COMMANDS.parser().parse_args(["start", "--task", "t"])
    assert started.review_rounds is None and started.resumes is None, "rounds and attempts go on while they make progress"
    assert agent_task_store.AgentTask.__dataclass_fields__["resumes"].default == 0 and not hasattr(started, "max_turns")


def test_no_file_that_runs_a_local_model_holds_a_cap_of_turns():
    found = [f"{path.relative_to(REPO)}:{number}: {line.strip()}" for path in RUNNER for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if TURN_CAP.search(line) and not line.lstrip().startswith(("#", '"""'))]
    assert not found, "a count of turns ends no run (docs/limits.md):\n" + "\n".join(found)


def test_no_token_cap_of_ours_sends_a_cards_work_back_and_a_card_is_sized_by_the_served_window():
    assert not [name for name in ("CAP", "COMPACTS_AT") if hasattr(cards, name)] and not hasattr(cards_run, "OVERSIZE")
    text = "\n".join(path.read_text(encoding="utf-8") for path in (SRC / "cards.py", SRC / "cards_run.py", SRC / "cards_cli.py"))
    assert not re.search(r"\b110_000\b|\b222_8\d\d\b|split the card|oversize", text), "a number of tokens of ours that is no model's window"
    served = cards_keep.window()
    assert served >= 1_048_576 and cards.most(served) == cards.compacts_at(served) // 2 > 110_000
