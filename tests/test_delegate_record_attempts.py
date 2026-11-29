"""The record and the notices of an agent's run, attempt by attempt.

PLUMBING ONLY: no model is served and no OpenCode runs. The model bridge, the hook, the board and git are real; the marked program of
tests/test_agent_task_review.py (NOT A MODEL and NOT OPENCODE) stands in the harness's place and the model side is the kit's
`CANNED-NOT-A-MODEL` server.
"""

from __future__ import annotations

import test_agent_task_review as review

from poolhouse import agent_task_record, agent_tasks

pytest_plugins = ["node_kit", "agent_task_kit"]
checked, ran = review.checked, review.ran


def events(name: str, kind: str) -> list[dict]:
    found, after, more = [], 0, True
    while more:
        page, after, more = agent_task_record.read(name, after)
        found += page
    return [each for each in found if each["kind"] == kind]


def told(world, name: str) -> list[tuple[str, str]]:
    entries = world.node.session(world.lead).read(limit=100).entries
    return [(e.fields.get("subject", ""), e.text) for e in entries if e.sender == name and e.fields.get("subject", "").startswith("agent_tasks")]


def test_a_run_broken_off_is_recorded_attempt_by_attempt_and_the_lead_is_told_of_the_break_and_the_restart(checked, capsys):
    checked.plan[:] = ["breaks", "up"]
    run = ran(checked, "break")
    assert run.status == 0 and [each for each in run.passes if each[0] == "work"] == [("work", 0, 0), ("work", 0, 1)], run.row
    attempts = [(each["phase"], each["attempt"]) for each in events(run.name, "attempt")]
    assert attempts[:2] == [("work", 0), ("work", 1)], attempts
    first = events(run.name, "attempt_end")[0]
    assert "the model server went away" in first["interrupted"] and first["why"], first
    assert any("interrupted:" in each["detail"] and each["state"] == "loading" for each in events(run.name, "state"))
    assert events(run.name, "model") and events(run.name, "call")
    subjects = [subject for subject, _text in told(checked, run.name)]
    assert subjects[:2] == ["agent notice: attempt ended in error", "agent notice: restart"], subjects
    assert subjects[-1].startswith("agent_tasks done"), subjects
    text = "\n".join(text for _subject, text in told(checked, run.name))
    assert "the model server went away" in text, text
    capsys.readouterr()
    assert agent_tasks.main(["follow", run.name]) == 0
    shown = capsys.readouterr().out
    assert "restart: work pass, attempt 1" in shown and "interrupted: the harness reported an error" in shown, shown


def test_the_runs_own_token_is_never_written_to_the_record(checked, tmp_path):
    script = tmp_path / "release" / "bin" / "opencode"
    said = 'ended("WORKER-WORDS done")'
    assert said in script.read_text()
    script.write_text(script.read_text().replace(
        said, 'ended("WORKER-WORDS done said=" + config["provider"]["poolhouse"]["options"]["apiKey"] + " END")'))
    run = ran(checked, "tell-token", "--no-review")
    token = run.row["text"].split("WORKER-WORDS done said=")[1].split(" END")[0]
    assert len(token) > 20, "the harness was given a token and said it"
    held = (agent_task_record.folder(run.name) / agent_task_record.FILE).read_text()
    assert "WORKER-WORDS done said=" in held and token not in held and "[REDACTED:" in held


def test_a_review_that_fails_is_recorded_and_told(checked):
    run = ran(checked, "reviewer-dies", "--review-rounds", "1")
    assert [each for each in events(run.name, "attempt_end") if each["phase"] == "review" and each["why"]], run.row
    assert "review pass 1" in dict(told(checked, run.name))["agent notice: attempt ended in error"]
