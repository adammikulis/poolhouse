"""The `windows` job leaves its steps out only for a change that cannot reach it (scripts/ci_windows.py)."""

from __future__ import annotations

import ast
import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
CI = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
WINDOWS = CI["jobs"]["windows"]


def rule():
    return importlib.import_module("ci_windows")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.hooksPath=none",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


def put(repo: Path, *paths: str) -> None:
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(f"{path}\n" * 20, encoding="utf-8")


def pull_request(repo: Path, change) -> Path:
    """A checkout as CI holds a pull request: a merge of ``change``'s commit into the base."""
    git(repo, "init", "-q", "-b", "0.3dev")
    put(repo, "docs/old.md", "src/old.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "work")
    change(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    git(repo, "checkout", "-q", "0.3dev")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "work")
    return repo


def run_step(repo: Path, output: Path) -> tuple[str, str]:
    """What the script says and what it writes for the steps after it."""
    output.write_text("")
    done = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "ci_windows.py"), "--event", "pull_request", "--base", "0.3dev",
                           "--repo", str(repo)], capture_output=True, text=True, env={**os.environ, "GITHUB_OUTPUT": str(output)})
    assert done.returncode == 0, done.stderr
    return done.stdout, output.read_text()


def test_a_change_of_documents_and_test_selection_is_left_out(tmp_path, tmp_path_factory):
    repo = pull_request(tmp_path, lambda repo: put(repo, "docs/a.md", "AGENTS.md", ".claude/skills/x/SKILL.md", "tests/test_ci_shards.py",
                                                    "scripts/affected.py"))
    said, output = run_step(repo, tmp_path_factory.mktemp("step") / "output")
    assert output == "run=false\n" and "is left out" in said and "'docs/a.md'" in said, said


@pytest.mark.parametrize("path", [
    "src/poolhouse/home.py",        # a path the list does not know
    "scripts/ci_windows.py",        # the rule itself
    "tests/test_node_windows.py",   # a test file the job names
    "docs/limits.md",               # a document the crate's tests open
    "docs/Limits.md",               # the same file to Windows
    "docs/a\n::error::b.md",        # a name Windows cannot hold, and that would be a workflow command if printed bare
    "docs/con.md",                  # a device name to Windows
], ids=["unknown", "rule", "job-test", "crate-document", "case", "line-break", "device"])
def test_a_path_that_may_reach_the_job_runs_it(tmp_path, path):
    if os.name == "nt" and not rule().portable(path):
        pytest.skip("Windows cannot make this file")
    run, why = rule().decide("pull_request", "0.3dev", pull_request(tmp_path, lambda repo: put(repo, "docs/a.md", path)))
    assert run and why.startswith(f"{path!r}:") and "\n" not in why, why


@pytest.mark.parametrize(("change", "said"), [
    (lambda repo: (repo / "docs/old.md").unlink(), "'docs/old.md': status D"),
    (lambda repo: git(repo, "mv", "src/old.py", "docs/moved.md"), "'src/old.py': not in the list"),
    (lambda repo: git(repo, "mv", "docs/old.md", "src/new.py"), "'src/new.py': not in the list"),
    pytest.param(lambda repo: (repo / "docs/link.md").symlink_to("old.md"), "mode 120000",
                 marks=pytest.mark.skipif(sys.platform == "win32", reason="an account may not make a link")),
], ids=["deleted", "renamed-from", "renamed-to", "link"])
def test_a_change_in_kind_runs_it(tmp_path, change, said):
    run, why = rule().decide("pull_request", "0.3dev", pull_request(tmp_path, change))
    assert run and said in why, why


@pytest.mark.parametrize(("event", "base"), [("pull_request", "main"), ("pull_request", "topic"), ("push", "0.3dev")])
def test_only_a_pull_request_into_development_is_left_out(tmp_path, event, base):
    repo = pull_request(tmp_path, lambda repo: put(repo, "docs/a.md"))
    assert rule().decide(event, base, repo)[0] and not rule().decide("pull_request", "0.3dev", repo)[0]


def test_an_empty_or_failed_diff_runs_it(tmp_path, tmp_path_factory):
    assert rule().decide("pull_request", "0.3dev", pull_request(tmp_path, lambda repo: None)) == (True, "the diff is empty")
    said, output = run_step(tmp_path_factory.mktemp("no-repository"), tmp_path_factory.mktemp("step") / "output")
    assert output == "" and "runs in full: the rule failed" in said, said


def test_a_head_that_is_not_the_merge_runs_it(tmp_path, tmp_path_factory):
    repo = pull_request(tmp_path, lambda repo: put(repo, "docs/a.md"))
    git(repo, "checkout", "-q", "work")
    said, output = run_step(repo, tmp_path_factory.mktemp("step") / "output")
    assert output == "" and "runs in full" in said and "not the merge" in said, said


def test_the_fixed_list_is_what_the_job_reads():
    named = {name for step in WINDOWS["steps"] for name in re.findall(r"tests/test_\w+\.py", str(step.get("run", "")))}
    assert named == {path for path in rule().READS if path.startswith("tests/")}
    seen, queue = set(), [*named, "tests/conftest.py"]
    while queue:   # the job's test files, conftest.py and every helper in tests/ that they import
        if (path := queue.pop()) in seen:
            continue
        seen.add(path)
        nodes = ast.walk(ast.parse((REPO / path).read_text(encoding="utf-8")))
        modules = [name for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom))
                   for name in [getattr(node, "module", None) or "", *(each.name for each in node.names)]]
        helpers = {file for name in modules
                   if (REPO / (file := f"tests/{name.removeprefix('tests.').replace('.', '/')}.py")).is_file()}
        others = {part for name in modules for part in name.split(".")} & {"affected", "affected_rules", "ci_shards"}
        others |= {file for file in helpers if Path(file).name.startswith("test_")}
        assert not others, f"{path} imports {others}, which a change may leave out"
        queue += helpers
    opened = {document for crate in ("poolhouse-node", "poolhouse-authority", "poolhouse-manifest")
              for source in (REPO / "app" / crate).rglob("*.rs")
              for document in re.findall(r"\.\./(docs/[\w./-]+)", source.read_text(encoding="utf-8"))}
    assert opened and opened <= set(rule().READS), opened


def test_the_job_always_reports_and_every_later_step_waits_for_the_first_to_leave_it_out():
    assert "pull_request" not in str(WINDOWS["if"]) and "needs" not in WINDOWS
    steps = WINDOWS["steps"]
    at = next(i for i, step in enumerate(steps) if step.get("id") == "scope")
    base = steps[at - 1]
    assert base["with"]["ref"] == "${{ github.event.pull_request.base.sha }}" and base["with"]["path"] == "trusted"
    assert base["continue-on-error"] and steps[at]["continue-on-error"], "an error here runs the job"
    assert base["if"] == steps[at]["if"] == "github.event_name == 'pull_request'"
    assert "python -I trusted/scripts/ci_windows.py" in steps[at]["run"]
    assert all("run" not in step and str(step["uses"]).startswith("actions/checkout@") for step in steps[:at])
    for step in steps[at + 1:]:
        assert "steps.scope.outputs.run != 'false'" in str(step.get("if", "")), step


def test_the_owned_process_tests_run_in_one_windows_job():
    jobs = [name for name, job in CI["jobs"].items()
            if any("tests/test_owned_windows.py" in str(step.get("run", "")) for step in job["steps"])]
    assert jobs == ["windows-process"]
