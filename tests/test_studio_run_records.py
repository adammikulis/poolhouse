"""A Studio run is a job of kind studio: its nodes' executions are the steps of its runs, and a process stopped between two writes loses nothing."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

from poolhouse import jobs
from poolhouse.studio.engine import WorkflowEngine
from poolhouse.studio.store import StudioStore

PRINCIPAL = {"id": "session-test", "scope": "board-test", "owner": True}
SRC = Path(__file__).resolve().parents[1] / "src"


def graph():
    return {"nodes": [{"id": "first", "type": "prompt", "version": 1, "parameters": {"template": "one"}, "bindings": {}},
                      {"id": "second", "type": "prompt", "version": 1, "parameters": {"template": "two"}, "bindings": {}}],
            "edges": [], "groups": {}, "layout": {}}


class Adapters:
    def immediate(self, node, inputs, context):
        return {"prompt": node["parameters"]["template"]}


def opened(tmp_path):
    store = StudioStore(tmp_path / "studio.ladybug")
    engine = WorkflowEngine(store, SimpleNamespace(files_root=tmp_path / "files", jobs={}), Adapters(), lambda principal, node, inputs: True)
    engine.close()
    return store, engine


def the_job(store, run):
    return jobs.load(run["id"], home=store.runs.store)


def test_a_run_is_a_job_of_kind_studio_and_each_node_that_executed_is_a_step_of_its_run(tmp_path):
    store, engine = opened(tmp_path)
    try:
        workflow = store.save_workflow(PRINCIPAL["scope"], "Example", graph())
        run = engine.submit(PRINCIPAL, workflow, [], "one")
        job = the_job(store, run)
        assert job.kind == "studio" and jobs.standing(job) == "running"
        [first] = jobs.runs(job)
        assert first.phase == "queued" and first.steps == ()
        done = engine.advance(run)
        assert done["state"] == "done"
        [ended] = jobs.runs(job)
        assert ended.outcome == "done" and [(s.name, s.outcome) for s in ended.steps] == [("first", "done"), ("second", "done")]
        assert jobs.standing(job) == "done"
        assert store.get("run", run["id"], PRINCIPAL["scope"]) == done
    finally:
        store.close()


def test_a_resume_is_a_new_run_of_the_same_job_and_a_cancel_is_a_stopped_one(tmp_path):
    store, engine = opened(tmp_path)
    try:
        workflow = store.save_workflow(PRINCIPAL["scope"], "Example", graph())
        run = engine.submit(PRINCIPAL, workflow, [], "one")
        engine.authorize = lambda principal, node, inputs: node is None
        blocked = engine.advance(run)
        assert {n["state"] for n in blocked["nodes"].values()} == {"blocked"}
        job = the_job(store, run)
        assert [r.outcome for r in jobs.runs(job)] == ["failed"] and jobs.runs(job)[0].steps == ()
        engine.authorize = lambda principal, node, inputs: True
        resumed = engine.advance(engine.resume(PRINCIPAL, run["id"]))
        assert resumed["state"] == "done"
        assert [r.outcome for r in jobs.runs(job)] == ["failed", "done"]
        assert [[(s.name, s.outcome) for s in r.steps] for r in jobs.runs(job)] == [[], [("first", "done"), ("second", "done")]]
        cancelled = engine.cancel(PRINCIPAL, engine.submit(PRINCIPAL, workflow, [], "two")["id"])
        assert cancelled["state"] == "cancelled"
        assert [r.outcome for r in jobs.runs(the_job(store, cancelled))] == ["stopped"]
        assert engine.resume(PRINCIPAL, cancelled["id"])["state"] == "queued"
        assert [r.outcome for r in jobs.runs(the_job(store, cancelled))] == ["stopped", ""]
    finally:
        store.close()


def test_an_interrupted_node_is_a_failed_step_with_an_interruption_and_comes_back_as_it_was_put(tmp_path):
    store, engine = opened(tmp_path)
    try:
        workflow = store.save_workflow(PRINCIPAL["scope"], "Example", graph())
        run = engine.submit(PRINCIPAL, workflow, [], "one")
        run["nodes"]["first"].update(state="running", job_id="missing-child")
        store.put("run", run)
        engine._recover()
        recovered = store.get("run", run["id"], PRINCIPAL["scope"])
        assert recovered["nodes"]["first"]["state"] == "interrupted"
        [only] = jobs.runs(the_job(store, run))
        [step] = only.steps
        assert (step.name, step.outcome) == ("first", "failed") and step.reason.startswith("interruption: ")
    finally:
        store.close()


STOP = textwrap.dedent("""
    import os, sys
    from pathlib import Path
    from types import SimpleNamespace
    from poolhouse.studio import run_records
    from poolhouse.studio.store import StudioStore
    from poolhouse.studio.engine import WorkflowEngine

    class Adapters:
        def immediate(self, node, inputs, context):
            return {"prompt": node["parameters"]["template"]}

    root = Path(sys.argv[1])
    store = StudioStore(root / "studio.ladybug")
    engine = WorkflowEngine(store, SimpleNamespace(files_root=root / "files", jobs={}), Adapters(), lambda p, n, i: True)
    engine.close()
    workflow = store.save_workflow("board-test", "Example", {"nodes": [{"id": "first", "type": "prompt", "version": 1,
                                   "parameters": {"template": "one"}, "bindings": {}}], "edges": [], "groups": {}, "layout": {}})
    principal = {"id": "session-test", "scope": "board-test", "owner": True}
    where = sys.argv[2]
    if where == "job":
        run_records.runner.save = lambda job: os._exit(9)
        engine.submit(principal, workflow, [], "one")
    elif where == "marker":
        run = engine.submit(principal, workflow, [], "one")
        original = Path.unlink
        Path.unlink = lambda self, *a, **k: os._exit(9) if self.parent.name == ".active" else original(self, *a, **k)
        engine.advance(run)
    elif where == "run":
        run = engine.submit(principal, workflow, [], "one")
        run["nodes"]["first"].update(state="running", job_id="studio-child")
        store.put("run", run)
        run["nodes"]["first"].update(state="done", outputs={"prompt": "kept result"})
        run_records.runner.write_run = lambda run: os._exit(9)
        store.put("run", run)
    os._exit(0)
""")


def stopped(tmp_path, where):
    stop = subprocess.run([sys.executable, "-c", STOP, str(tmp_path), where], env={**os.environ, "PYTHONPATH": str(SRC)}, check=False)
    assert stop.returncode == 9, where
    return StudioStore(tmp_path / "studio.ladybug")


def test_a_process_stopped_before_a_new_run_has_its_job_leaves_no_run_and_the_same_submission_makes_exactly_one(tmp_path):
    store = stopped(tmp_path, "job")
    try:
        assert store.records("run", PRINCIPAL["scope"]) == [] and store.tracked_runs() == []
        engine = WorkflowEngine(store, SimpleNamespace(files_root=tmp_path / "files", jobs={}), Adapters(), lambda p, n, i: True)
        engine.close()
        workflow = store.save_workflow(PRINCIPAL["scope"], "Example", graph())
        again = engine.submit(PRINCIPAL, workflow, [], "one")
        assert [r["id"] for r in store.records("run", PRINCIPAL["scope"])] == [again["id"]] and len(store.tracked_runs()) == 1
    finally:
        store.close()


def test_a_process_stopped_between_a_nodes_result_and_its_step_loses_the_result_and_never_reports_it_done(tmp_path):
    store = stopped(tmp_path, "run")
    try:
        [run] = store.records("run", PRINCIPAL["scope"])
        assert run["nodes"]["first"]["outputs"] == {"prompt": "kept result"}, "the result was written before the step ended"
        assert run["nodes"]["first"]["state"] == "running" and run["nodes"]["first"]["job_id"] == "studio-child"
        assert [r["id"] for r in store.tracked_runs()] == [run["id"]]
    finally:
        store.close()


def test_a_process_stopped_between_a_runs_end_and_its_marker_leaves_a_done_run_that_is_no_longer_tracked(tmp_path):
    store = stopped(tmp_path, "marker")
    try:
        [run] = store.records("run", PRINCIPAL["scope"])
        assert run["state"] == "done" and run["nodes"]["first"]["state"] == "done"
        assert store.tracked_runs() == []
        assert not list((store.runs.store / ".active").glob("*"))
    finally:
        store.close()
