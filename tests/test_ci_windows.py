"""The `windows` job leaves its steps out only for a change that cannot reach it (scripts/ci_windows.py)."""

from __future__ import annotations

import importlib
import os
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


def put(repo: Path, path: str, text: str = "x\n") -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text, encoding="utf-8")


def pull_request(tmp_path: Path, change, before: tuple[str, ...] = ("docs/old.md",)) -> Path:
    """A checkout as CI holds a pull request: a merge of ``change``'s commit into the base."""
    repo = tmp_path / "merge"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "0.3dev")
    for path in before:
        put(repo, path, f"{path}\n" * 20)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "checkout", "-q", "-b", "work")
    change(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    git(repo, "checkout", "-q", "0.3dev")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "work")
    return repo


def adding(*paths: str):
    return lambda repo: [put(repo, path) for path in paths]


def decided(repo: Path, event: str = "pull_request", base: str = "0.3dev") -> tuple[bool, str]:
    return rule().decide(event, base, repo, REPO)


def test_a_change_of_documents_and_test_selection_is_left_out(tmp_path):
    repo = pull_request(tmp_path, adding("docs/test-execution.md", "scripts/affected.py", "scripts/affected_rules.py",
                                         "scripts/ci_shards.py", "tests/README.md", "tests/test_ci_shards.py", "AGENTS.md",
                                         ".claude/skills/x/SKILL.md"))
    run, why = decided(repo)
    assert not run, why


@pytest.mark.parametrize("path", [
    "src/poolhouse/home.py", "app/poolhouse-node/src/lib.rs", "app/Cargo.lock", "packaging/install.ps1", "packaging/build.py",
    "pyproject.toml", "src/poolhouse/requirements.lock", "contracts/node/vectors.json", "patches/llama.cpp/verified.json",
    "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md",
    ".github/workflows/ci.yml", "scripts/ci_windows.py",
    "tests/conftest.py", "tests/test_node_windows.py", "tests/test_confinement_windows.py", "tests/test_windows_launcher_acl.py",
    "tests/test_setup_project_windows.py", "tests/daemon_guard.py", "tests/kit/bench.py", "tests/heavy-modules.txt",
    "scripts/testslots.py", "scripts/testbox.py", "scripts/testsecrets.py", "scripts/testoptions.py",
    "docs/limits.md",
    "something/new.txt", "budgets.json", ".gitattributes",
    "docs/con.md", "docs/a:b.md", "docs/trailing.",
])
def test_a_path_the_job_reads_or_the_rule_does_not_know_runs_it(tmp_path, path):
    if os.name == "nt" and not rule().portable(path):
        pytest.skip("Windows cannot make this file")
    run, why = decided(pull_request(tmp_path, adding("docs/a.md", path)))
    assert run and why.startswith(f"{path}:"), why


def test_a_rename_is_judged_by_both_of_its_paths(tmp_path):
    before = ("docs/kept.md", "src/poolhouse/moved.py")
    for name, old, new, runs in (("safe", "docs/kept.md", "docs/renamed.md", False),
                                 ("from", "src/poolhouse/moved.py", "docs/moved.md", True),
                                 ("to", "docs/kept.md", "src/poolhouse/kept.py", True)):
        (tmp_path / name).mkdir()
        repo = pull_request(tmp_path / name, lambda each, old=old, new=new: ((each / new).parent.mkdir(parents=True, exist_ok=True),
                                                                             git(each, "mv", old, new)), before)
        assert [status for status, _, _ in rule().changed(repo)] == ["R"]
        run, why = decided(repo)
        assert run is runs, (name, why)


def test_a_deleted_file_runs_it(tmp_path):
    run, why = decided(pull_request(tmp_path, lambda repo: (repo / "docs/old.md").unlink()))
    assert run and "docs/old.md: status D" in why, why


@pytest.mark.skipif(sys.platform == "win32", reason="an account may not make a link")
def test_a_link_runs_it(tmp_path):
    run, why = decided(pull_request(tmp_path, lambda repo: (repo / "docs/link.md").symlink_to("old.md")))
    assert run and "mode 120000" in why, why


def test_an_empty_diff_runs_it(tmp_path):
    assert decided(pull_request(tmp_path, lambda repo: None)) == (True, "the diff is empty")


@pytest.mark.parametrize(("event", "base"), [("pull_request", "main"), ("pull_request", "topic"), ("push", "0.3dev"),
                                             ("workflow_dispatch", "0.3dev")])
def test_only_a_pull_request_into_development_is_left_out(tmp_path, event, base):
    repo = pull_request(tmp_path, adding("docs/a.md"))
    assert decided(repo, event, base)[0]
    assert not decided(repo)[0]


def run_the_rule(repo: Path, tmp_path: Path) -> tuple[str, str]:
    output = tmp_path / "github-output"
    output.write_text("")
    done = subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "ci_windows.py"), "--event", "pull_request", "--base", "0.3dev",
                           "--repo", str(repo)], capture_output=True, text=True, env={**os.environ, "GITHUB_OUTPUT": str(output)})
    assert done.returncode == 0, done.stderr
    return done.stdout, output.read_text()


def test_the_step_writes_only_the_word_that_leaves_the_job_out(tmp_path):
    said, output = run_the_rule(pull_request(tmp_path, adding("docs/a.md")), tmp_path)
    assert output == "run=false\n" and "is left out" in said and "docs/a.md" in said


def test_a_diff_that_fails_runs_it(tmp_path):
    for name in ("no-repository", "one-commit"):
        (tmp_path / name).mkdir()
    lone = tmp_path / "one-commit"
    git(lone, "init", "-q")
    git(lone, "commit", "-q", "--allow-empty", "-m", "base")
    for repo in (tmp_path / "no-repository", lone):
        said, output = run_the_rule(repo, tmp_path)
        assert output == "" and "runs in full: the rule failed" in said, said


def test_what_the_job_reads_is_found_from_its_steps_and_their_imports():
    reads = rule().used(REPO)
    assert set(rule().job_tests(REPO)) <= reads
    assert {"tests/conftest.py", "tests/daemon_guard.py", "scripts/testslots.py", "docs/limits.md"} <= reads
    assert not {"scripts/affected.py", "scripts/affected_rules.py", "scripts/ci_shards.py"} & reads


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
