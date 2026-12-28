"""``bench agentic``: the task trees, the soundness check and the run that grades and keeps.

The repositories and git are real. Plumbing only past that: the agent, its job record and every test outcome are
CANNED, written by this file. No model is loaded and none of these numbers says anything about a model.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from poolhouse import bench, runtime_git
from poolhouse.bench import agentic, scoreboard
from poolhouse.testing.canned import CANNED_MARKER


def made(tmp_path: Path) -> tuple[Path, str, str]:
    """A repository with a base commit and a later fix."""
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    runtime_git.git(repo, "init", "--quiet")
    shas = []
    for said in ("before", "after"):
        (repo / "code.txt").write_text(said)
        (repo / "tests" / "test_code.txt").write_text(f"{said} {CANNED_MARKER}")
        runtime_git.git(repo, "add", "code.txt", "tests/test_code.txt")
        runtime_git.git(repo, "-c", "user.name=canned", "-c", "user.email=canned@localhost", "commit", "--quiet",
                        "-m", said)
        shas.append(runtime_git.git(repo, "rev-parse", "HEAD"))
    return repo, shas[0], shas[1]


def test_a_task_tree_holds_the_base_commit_and_nothing_later(tmp_path):
    repo, base, fix = made(tmp_path)
    tree = agentic.tree(repo, base, tmp_path / "task")
    assert (tree / "code.txt").read_text() == "before"
    assert runtime_git.git(tree, "rev-list", "--all").split() == [base]
    assert runtime_git.git(tree, "cat-file", "-t", fix, check=False) != "commit"


def test_a_task_whose_tests_do_not_fail_at_its_base_is_unsound(tmp_path, monkeypatch):
    repo, base, fix = made(tmp_path)
    task = agentic.Task("canned", base, fix, CANNED_MARKER, ("tests/test_a.py::test_one", "tests/test_a.py::test_two"))
    said = iter([(1, "FAILED tests/test_a.py::test_one - canned"), (1, "FAILED tests/test_a.py::test_one - canned\n"
                 "FAILED tests/test_a.py::test_two - canned"), (0, "2 passed")])
    monkeypatch.setattr(agentic, "_tested", lambda folder, task, repo: next(said))
    assert agentic.check(task, repo, tmp_path / "one").endswith("do not fail: tests/test_a.py::test_two")
    assert agentic.check(task, repo, tmp_path / "two") == ""


def test_run_grades_what_the_agent_committed_and_scores_reads_the_rate(tmp_path, monkeypatch, capsys):
    repo, base, fix = made(tmp_path)
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps({"tasks": [{"id": name, "base": base, "fix": fix, "prompt": CANNED_MARKER,
                                            "tests": ["tests/test_a.py::test_one"]} for name in ("good", "bad")]}))
    real = agentic.subprocess.run

    def canned_start(argv, **kw):
        if "job" not in argv:
            return real(argv, **kw)
        name = argv[argv.index("--name") + 1].split("-")[0]
        return SimpleNamespace(stdout=f"started {name} (pid 1) for canned\n", stderr="")

    monkeypatch.setattr(agentic.subprocess, "run", canned_start)
    monkeypatch.setattr(agentic, "_command", lambda *words: ["canned", *words])
    monkeypatch.setattr(agentic.agent_job_record, "state_of", lambda name: ("done", ""))
    monkeypatch.setattr(agentic.agent_job_record, "ended_as", lambda name: "done")
    monkeypatch.setattr(agentic.agent_job_record, "result", lambda name: {"tree": {"commit": base}})
    monkeypatch.setattr(agentic.agent_job_grade, "record", lambda name: {
        "run": {"name": name, "state": "done", "seconds": 3.0, "kind": "agentic",
                "served": {"file": "canned-Q4_K_M.gguf", "settings": {"slots": 2}},
                "tokens": {"output_tokens": 70, "turns": 4}}, "grades": []})
    monkeypatch.setattr(agentic, "_tested", lambda folder, task, repo: (0 if task.id == "good" else 1, ""))
    kept = str(tmp_path / "runs.ladybug")
    args = bench._parser().parse_args(["agentic", "run", "--tasks", str(tasks), "--repo", str(repo), "--model",
                                       "canned", "--parallel", "2", "--kept", kept])
    assert args.run(args) == 0
    assert "1/2 passed" in capsys.readouterr().out
    (run,) = bench.runs(kept)
    assert [(r["task"], r["passed"], r["output_tokens"], r["turns"]) for r in run["rows"]] == [
        ("good", True, 70, 4), ("bad", False, 70, 4)]
    assert run["server"]["parallel"] == 2 and run["server"]["wall_s"] >= 0
    (line,) = scoreboard.lines([run])
    assert (line.suite.split(":")[0], line.passed, len(line.tasks), line.facts.quant) == ("agentic-tasks", 1, 2, "Q4_K_M")
    assert line.passed_per_hour and line.total("output_tokens") == 140
