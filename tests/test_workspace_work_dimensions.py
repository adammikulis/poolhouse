"""Tests of src/poolhouse/workspace/work_dimensions.py: the per-actor and per-model-runtime views `views` derives from the ledger's standings.

The rows are the shape the real ledger gives (`WorkLedger.standings`: each row has `evidence` and `contributions`),
built by hand here so the views are read without a ledger.
"""

import pytest

from poolhouse.workspace.work_dimensions import views

POLICY = "one-award-per-task; dimensions are overlapping views"
AWARD = {"policy": "completion-quality-v1", "currency": "work-credit", "base": 10, "quality_bonus": 0,
         "total": 10, "quality": []}


DEFAULTS = {"outcome": "accepted", "verified_at": 1000.0, "model": "first.gguf", "runtime": "llama.cpp",
            "model_source": "local", "runtime_source": "reviewed", "artifact": "artifact-one",
            "broker_runtime": "broker-1", "alias": None, "device_id": "device-one", "award": AWARD, "review": None}


def outcome(agent, completion, **changed):
    """One ledger row: a reviewed attempt (`contributions`) and, with `award`, the verified evidence it earned.

    Keyword arguments override the `DEFAULTS` for this row.
    """
    fields = {**DEFAULTS, **changed}
    provenance = {"model": fields["model"], "runtime": fields["runtime"], "model_source": fields["model_source"],
                  "runtime_source": fields["runtime_source"],
                  "artifact": {"id": fields["artifact"]} if fields["artifact"] else None,
                  "broker_runtime": fields["broker_runtime"], "device_id": fields["device_id"]}
    if fields["alias"]:
        provenance["alias"] = fields["alias"]
    item = {"completion": completion, "agent": agent, "outcome": fields["outcome"],
            "verified_at": fields["verified_at"], "provenance": provenance}
    if fields["review"] is not None:
        item["review"] = fields["review"]
    row = {"agent": agent, "verified_tasks": 0, "evidence": [], "contributions": [item]}
    if fields["award"] is not None:
        row["evidence"].append({"completion": completion, "award": fields["award"], "id": f"work:{completion}"})
    return row


def test_an_empty_team_gives_empty_views_and_the_award_policy():
    result = views([])
    assert result == {"agents": [], "models": [], "award_policy": POLICY}


def test_two_agents_give_two_agent_rows_sorted_by_id_with_members_and_verified_tasks():
    team = [outcome("zeta", 1, award=AWARD), outcome("alpha", 2, award=AWARD)]
    result = views(team)["agents"]
    assert [row["id"] for row in result] == ["alpha", "zeta"]
    assert [row["members"] for row in result] == [["alpha"], ["zeta"]]
    assert [row["verified_tasks"] for row in result] == [1, 1]


def test_only_accepted_outcomes_with_an_award_count_as_verified():
    team = [outcome("worker", 1, award=AWARD),
            outcome("worker", 2, outcome="rejected"),
            outcome("worker", 3, outcome="blocked_infrastructure")]
    row = views(team)["agents"][0]
    assert row["verified_tasks"] == 1
    assert len(row["evidence"]) == 3
    assert row["work_reputation"]["outcomes"] == {"accepted": 1, "rejected": 1, "blocked_infrastructure": 1}


def test_the_agent_filter_keeps_only_that_agents_outcomes_in_both_views():
    team = [outcome("alpha", 1, award=AWARD), outcome("zeta", 2, award=AWARD)]
    result = views(team, agent="alpha")
    assert [row["id"] for row in result["agents"]] == ["alpha"]
    assert result["agents"][0]["members"] == ["alpha"]
    assert len(result["models"]) == 1 and result["models"][0]["members"] == ["alpha"]
    assert result["models"][0]["verified_tasks"] == 1


def test_two_agents_who_ran_the_same_model_runtime_and_artifact_are_one_model_row():
    team = [outcome("alpha", 1, award=AWARD), outcome("zeta", 2, award=AWARD)]
    rows = views(team)["models"]
    assert len(rows) == 1
    assert rows[0]["members"] == ["alpha", "zeta"]
    assert rows[0]["verified_tasks"] == 2


def test_a_different_model_is_another_model_row():
    team = [outcome("alpha", 1, award=AWARD), outcome("alpha", 2, model="second.gguf", award=AWARD)]
    rows = views(team)["models"]
    assert len(rows) == 2
    assert sorted(row["model"] for row in rows) == ["first.gguf", "second.gguf"]


def test_the_two_views_carry_their_dimension_and_only_the_model_view_carries_the_execution_fields():
    team = [outcome("alpha", 1, award=AWARD)]
    result = views(team)
    agent_row, model_row = result["agents"][0], result["models"][0]
    assert agent_row["dimension"] == "agent"
    assert model_row["dimension"] == "model-runtime"
    for field in ("model", "runtime", "model_source", "runtime_source", "artifact", "broker_runtime"):
        assert field in model_row
        assert field not in agent_row
    assert model_row["model"] == "first.gguf" and model_row["runtime"] == "llama.cpp"
    assert model_row["model_source"] == "local" and model_row["runtime_source"] == "reviewed"
    assert model_row["artifact"] == {"id": "artifact-one"} and model_row["broker_runtime"] == "broker-1"


def test_twenty_five_outcomes_page_twenty_then_five_newest_first():
    team = [outcome("worker", number, verified_at=float(number), award=AWARD) for number in range(1, 26)]
    first = views(team)["agents"][0]
    assert len(first["evidence"]) == 20 and first["evidence_held"] == 5
    assert [item["verified_at"] for item in first["evidence"]] == [float(number) for number in range(25, 5, -1)]
    second = views(team, offset=20)["agents"][0]
    assert len(second["evidence"]) == 5 and second["evidence_held"] == 0
    assert [item["verified_at"] for item in second["evidence"]] == [5.0, 4.0, 3.0, 2.0, 1.0]


def test_an_outcome_with_no_award_carries_no_award_and_does_not_count_as_verified():
    team = [outcome("worker", 1, award=None), outcome("worker", 2, award=AWARD)]
    row = views(team)["agents"][0]
    assert row["verified_tasks"] == 1
    assert [item["award"] for item in row["evidence"]] == [None, AWARD]


def test_provenance_aliases_of_one_agent_are_collected_and_sorted():
    team = [outcome("worker", 1, alias="b", award=AWARD),
            outcome("worker", 2, alias="a", award=AWARD),
            outcome("worker", 3, award=AWARD)]
    row = views(team)["agents"][0]
    assert row["aliases"] == ["a", "b"]


def test_a_missing_provenance_reads_as_an_empty_one_without_raising():
    row = {"agent": "worker", "verified_tasks": 0, "evidence": [],
           "contributions": [{"completion": 1, "agent": "worker", "outcome": "accepted", "verified_at": 1000.0}]}
    result = views([row])
    assert result["agents"][0]["verified_tasks"] == 0
    assert len(result["agents"][0]["evidence"]) == 1
    assert len(result["models"]) == 1 and result["models"][0]["verified_tasks"] == 0
    assert result["models"][0]["model"] is None and result["models"][0]["model_source"] is None


@pytest.mark.parametrize("field, other", [("model", "second.gguf"), ("runtime", "mlx"), ("model_source", "broker"),
                                          ("broker_runtime", "broker-2")])
def test_each_execution_field_that_differs_makes_another_model_row(field, other):
    team = [outcome("alpha", 1, award=AWARD),
            outcome("alpha", 2, **{field: other}, award=AWARD)]
    assert len(views(team)["models"]) == 2


def test_the_artifact_and_the_device_id_key_the_model_row_together():
    team = [outcome("alpha", 1, award=AWARD),
            outcome("alpha", 2, artifact="artifact-two", award=AWARD),
            outcome("alpha", 3, artifact=None, device_id="device-two", award=AWARD)]
    rows = views(team)["models"]
    assert len(rows) == 3
    assert {str(row["artifact"]) for row in rows} == {"{'id': 'artifact-one'}", "{'id': 'artifact-two'}", "None"}


def test_a_contribution_without_a_reviewed_evidence_entry_counts_in_the_view_but_not_as_verified():
    team = [outcome("worker", 1, award=None, review={"quality": 90, "reliability": 80, "reason": "Independent review passed."})]
    row = views(team)["agents"][0]
    assert row["verified_tasks"] == 0 and len(row["evidence"]) == 1
    assert row["work_reputation"]["reliability"] == 66.67
    assert row["economy"]["earned"] == 0
