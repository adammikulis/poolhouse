"""``bench scores`` and the one shape of a task and a run.

Plumbing only: every run, job record and harness line here is CANNED, written by this file. No model is loaded and
none of these numbers says anything about a model.
"""

from __future__ import annotations

import json

from poolhouse import agent_job_grade, agent_job_review, agent_job_stream, bench
from poolhouse.bench.record import Facts, Task
from poolhouse.testing.canned import CANNED_MARKER


def test_a_figure_that_was_not_measured_is_empty_never_zero():
    bare = Task.of({"item": "a", "passed": False, "seconds": 2.0, "completion_tokens": 0, "prompt_tokens": 0})
    assert bare.output_tokens is bare.prompt_tokens is bare.reasoning_tokens is bare.decode_tps is bare.model_s is None
    said = Task.of({"question": "q", "seconds": 4.0, "queued": 1.0, "first_token": 0.5, "calls": 3, "cached_tokens": 0,
                    "completion_tokens": 7, "draft_tokens": 10, "draft_taken": 6, "timed_out": True})
    assert (said.model_s, said.ttft_s, said.turns, said.cached_tokens, said.output_tokens) == (3.0, 0.5, 3, 0, 7)
    assert (said.draft_n, said.draft_n_accepted, said.error, said.passed) == (10, 6, "timeout", None)
    assert Facts.of({"model": "m-Q4_K_M.gguf"}).load_s is None and Facts.of({"model": "m-Q4_K_M.gguf"}).file_bytes is None


def run_of(model, passed, seconds, tokens, resident):
    """A CANNED kept run of the same two tasks."""
    rows = [{"item": f"t{n}", "passed": n < passed, "seconds": seconds, "completion_tokens": tokens,
             "predicted_n": 100, "predicted_ms": 1000.0 * (n + 1)} for n in range(2)]
    return {"kind": "quants-tasks", "at": model, "rows": rows,
            "server": {"model": f"{model}.gguf", "settings": {"items": CANNED_MARKER, "parallel": 2},
                       "resident_bytes": resident, "wall_s": seconds * 2, "thinking": "off"}}


def test_scores_compares_models_and_marks_the_unbeaten_ones(tmp_path, capsys):
    store = tmp_path / "runs.ladybug"
    for one in (run_of("quick", 1, 1.0, 50, 4 << 30), run_of("right", 2, 9.0, 500, 8 << 30),
                run_of("beaten", 1, 5.0, 900, 9 << 30)):
        bench.save(store, one["rows"], kind=one["kind"], label=one["at"], server=one["server"])
    args = bench._parser().parse_args(["scores", "--kept", str(store), "--no-jobs", "--json"])
    assert args.run(args) == 0
    found = {line["file"]: line for line in json.loads(capsys.readouterr().out)}
    assert found["quick.gguf"]["best"] == ["time", "tokens", "memory"] == found["right.gguf"]["best"]
    assert found["beaten.gguf"]["best"] == []
    right = found["right.gguf"]
    assert (right["passed"], right["attempts"], right["total_output_tokens"], right["passed_per_hour"]) == (2, 2, 1000, 400)
    assert right["total_reasoning_tokens"] is None and right["energy_j"] is None
    assert right["decode_tps_p10_p50_p90"] == [55.0, 75.0, 95.0] and right["interval"][0] < 1.0
    args.json = False
    assert args.run(args) == 0
    said = capsys.readouterr().out
    assert "right.gguf" in said and "2/2" in said and "time,tokens,memory" in said


def test_a_job_run_keeps_reasoning_and_failed_calls_and_reads_as_the_same_task():
    stream = agent_job_stream.Stream(lambda part: None, None)
    for row in ({"type": "step_start"},
                {"type": "tool_use", "part": {"tool": "bash", "state": {"status": "error", "output": CANNED_MARKER}}},
                {"type": "step_finish", "part": {"reason": "stop", "tokens": {"input": 10, "output": 20, "reasoning": 5,
                                                                              "cache": {"read": 30}}}}):
        stream.line(json.dumps(row).encode())
    spent = agent_job_review.spent([stream.answer(0).spent])
    assert (spent.output_tokens, spent.reasoning_tokens, spent.failed_tool_calls) == (25, 5, 1)
    tokens = {"turns": 1, "input_tokens": 10, "output_tokens": 25, "cache_read_tokens": 30, "cache_creation_tokens": 0,
              "model_seconds": 2.0, "reasoning_tokens": 5, "tool_calls": 1, "failed_tool_calls": 1}
    assert set(tokens) == set(agent_job_grade.TOKENS)
    held = {"run": {"name": "canned", "state": "done", "seconds": 9.0, "tokens": tokens},
            "grades": [{"kind": "grade", "verified": True, "verdict": "correct"}]}
    task = Task.of(agent_job_grade.task_row(held))
    assert (task.passed, task.wall_s, task.model_s, task.prompt_tokens, task.cached_tokens) == (True, 9.0, 2.0, 40, 30)
    assert (task.output_tokens, task.reasoning_tokens, task.tool_calls, task.failed_tool_calls) == (25, 5, 1, 1)
    silent = Task.of(agent_job_grade.task_row({"run": {"state": "failed", "tokens": dict.fromkeys(agent_job_grade.TOKENS, 0)},
                                               "grades": []}))
    assert silent.passed is silent.output_tokens is silent.prompt_tokens is silent.cached_tokens is None
    assert silent.error == "failed"
