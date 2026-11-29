"""Task commands preserve the run and event identity across delivery."""

import pytest

from poolhouse.workspace import testruns, tools


class TaskEvents:
    def __init__(self):
        self.events = []

    def get(self, ident):
        return {"scope": {}}

    def event(self, envelope):
        self.events.append(envelope)
        return {"status": "applied", "event_id": envelope["event_id"], "receipt_id": "receipt"}


def test_checkpoint_submits_a_fenced_event_with_evidence(monkeypatch):
    tasks = TaskEvents()
    monkeypatch.setattr(testruns, "evidence", lambda entries, held, commit: [{"id": "entry"}])
    result = testruns.checkpoint(tasks, "task", "run-1", "event-1", {"summary": "saved", "test_entry": "entry"})
    assert tasks.events == [{"task": "task", "run": "run-1", "event_id": "event-1", "operation": "checkpoint",
                             "payload": {"summary": "saved"}, "evidence": {"entries": [{"id": "entry"}]}}]
    assert result["test_evidence"] == [{"id": "entry"}]


def test_tools_require_the_run_and_caller_supplied_event_id(monkeypatch):
    tasks = TaskEvents()
    monkeypatch.setattr(tools, "_session", lambda: object())
    monkeypatch.setattr(tools, "Tasks", lambda _: tasks)
    tools.workspace_task_checkpoint("task", "run-1", "event-1", {"summary": "saved"})
    assert tasks.events[0]["run"] == "run-1"
    assert tasks.events[0]["event_id"] == "event-1"
    with pytest.raises(TypeError):
        tools.workspace_task_checkpoint("task", {"summary": "old unfenced call"})


def test_submission_binds_verified_evidence_and_wire_usage(monkeypatch):
    tasks = TaskEvents()
    monkeypatch.setattr(testruns, "evidence", lambda entries, held, commit: [{"id": entries[0], "commit": commit}])
    value = {"artifacts": {"result": "a" * 64}, "checks": [{"name": "test", "passed": True}],
             "usage": {"wall_seconds": 1.5}, "provenance": {"commit": "abc"}, "test_entries": ["entry"]}
    testruns.submit(tasks, "task", "old-run", "event-2", value)
    event = tasks.events[0]
    assert (event["run"], event["event_id"], event["operation"]) == ("old-run", "event-2", "submit")
    assert event["payload"]["usage"] == {"wall_ms": 1500}
    assert event["evidence"] == {"entries": [{"id": "entry", "commit": "abc"}]}


def test_stale_run_receipt_is_not_retargeted_to_a_new_run():
    class Reassigned(TaskEvents):
        def event(self, envelope):
            self.events.append(envelope)
            return {"status": "stale", "event_id": envelope["event_id"], "receipt_id": "receipt"}

    tasks = Reassigned()
    receipt = testruns.checkpoint(tasks, "task", "old-run", "event-3", {"summary": "late"})
    assert receipt["status"] == "stale"
    assert len(tasks.events) == 1 and tasks.events[0]["run"] == "old-run"
