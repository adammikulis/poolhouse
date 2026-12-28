"""weakened-assertions covers every helper file under tests/ that holds an assertion, and names a test that left a covered file."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest
from test_weakened_merge_bases import HOOK, git, sh

REPO = Path(__file__).resolve().parent.parent
HELPER = "tests/kit/scene.py"
FORMS = {
    "assert": "    assert done.returncode == 0, done.stderr\n",
    "raise": "    raise AssertionError('never happened')\n",
    "fail": "    pytest.fail('a real port was touched')\n",
    "raises": "    with pytest.raises(PermissionError):\n        done()\n",
}
BODY = "def stop(done):\n" + FORMS["assert"] + "    assert done.stdout\n"
LESS = "def stop(done):\n" + FORMS["assert"]
SKIP, MARK = "pytest." + "skip", "pytest.mark." + "skip"
"""Assembled, so the check does not read this file's own repositories' skips as skips of this file."""


def load():
    loader = importlib.machinery.SourceFileLoader("_poolhouse_weakened_helpers", str(HOOK))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def put(repo: Path, files: dict[str, str | None], message: str) -> None:
    """Commit ``files`` (a None body deletes the file)."""
    for name, body in files.items():
        if body is None:
            git(repo, "rm", "-q", name)
            continue
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(body)
        git(repo, "add", name)
    git(repo, "commit", "-qm", message, "--no-verify")


def branched(tmp_path: Path, base: dict[str, str]) -> Path:
    """A repository on `work`, cut from `dev` which holds ``base``."""
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "dev")
    put(repo, base, "base")
    git(repo, "checkout", "-qb", "work")
    return repo


def check(repo: Path, *args: str):
    return sh(repo, sys.executable, str(HOOK), *(args or ("--against", "dev")))


def attest(repo: Path) -> None:
    done = sh(repo, "git", "-c", "user.name=agent-reviewer", "commit", "-q", "--allow-empty", "--no-verify",
              "--author=agent-reviewer <agent-reviewer@example.invalid>", "-m", "review\n\nReviewed-by-second: agent-reviewer")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("path", [HELPER, "tests/authority_kit.py", "tests/conftest.py", "tests/pool_check/steps_x.py"])
@pytest.mark.parametrize("form", sorted(FORMS))
def test_a_lost_assertion_in_a_helper_file_is_reported(tmp_path, path, form) -> None:
    repo = branched(tmp_path, {path: "def helper(done):\n" + FORMS[form] + "    return done\n"})
    put(repo, {path: "def helper(done):\n    return done\n"}, "trim\n\nAuthor-agent: agent-writer")
    done = check(repo)
    assert done.returncode == 1 and f"{path}: 1 fewer assertions" in done.stderr, (done.returncode, done.stderr)


def test_a_deleted_helper_file_is_reported(tmp_path) -> None:
    repo = branched(tmp_path, {HELPER: BODY})
    put(repo, {HELPER: None}, "drop")
    done = check(repo)
    assert done.returncode == 1 and f"{HELPER}: 2 fewer assertions" in done.stderr, (done.returncode, done.stderr)


def test_a_skip_added_to_a_helper_file_is_reported(tmp_path) -> None:
    repo = branched(tmp_path, {HELPER: BODY})
    put(repo, {HELPER: BODY + f"\n\ndef need():\n    {SKIP}('no')\n"}, "skip")
    done = check(repo)
    assert done.returncode == 1 and f"{HELPER}: added {SKIP}" in done.stderr, (done.returncode, done.stderr)


def test_only_the_helper_that_held_an_assertion_is_listed(tmp_path) -> None:
    plain = "tests/plain_kit.py"
    repo = branched(tmp_path, {HELPER: BODY, plain: "A = 1\nB = 2\n"})
    put(repo, {HELPER: LESS, plain: "A = 1\n"}, "trim")
    done = check(repo)
    assert done.returncode == 1 and HELPER in done.stderr and plain not in done.stderr, (done.returncode, done.stderr)


def test_the_commit_hook_reports_a_staged_helper_loss(tmp_path) -> None:
    repo = branched(tmp_path, {HELPER: BODY})
    (repo / HELPER).write_text(LESS)
    git(repo, "add", HELPER)
    done = check(repo, "--staged")
    assert done.returncode == 1 and f"{HELPER}: 1 fewer assertions" in done.stderr, (done.returncode, done.stderr)


def test_a_merge_resolved_by_hand_that_drops_a_helper_assertion_is_reported(tmp_path) -> None:
    repo = branched(tmp_path, {HELPER: BODY})
    put(repo, {HELPER: BODY.replace("done.stdout", "done.stdout.strip()")}, "ours")
    git(repo, "checkout", "-q", "dev")
    put(repo, {HELPER: BODY.replace("done.stdout", "not done.stderr")}, "theirs")
    git(repo, "checkout", "-q", "work")
    assert sh(repo, "git", "merge", "--no-commit", "--no-ff", "dev").returncode == 1
    (repo / HELPER).write_text(LESS)
    git(repo, "add", HELPER)
    done = check(repo, "--staged")
    assert done.returncode == 1 and f"{HELPER}: 1 fewer assertions" in done.stderr, (done.returncode, done.stderr)


def test_a_move_between_helper_files_passes_once_a_second_reviewer_attests(tmp_path) -> None:
    repo = branched(tmp_path, {HELPER: BODY})
    put(repo, {HELPER: LESS, "tests/kit/stop.py": "def out(done):\n    assert done.stdout\n"}, "move\n\nAuthor-agent: agent-writer")
    assert check(repo).returncode == 1
    attest(repo)
    done = check(repo)
    assert done.returncode == 0, done.stderr


def test_a_test_moved_into_an_uncovered_file_is_named_with_the_skip_it_gained(tmp_path) -> None:
    source, target = "tests/test_x_guard.py", "tests/test_split.py"
    repo = branched(tmp_path, {source: "def test_denied():\n    assert deny()\n"})
    put(repo, {source: None}, "gone")
    put(repo, {target: f"import pytest\n\n\n@{MARK}\ndef test_denied():\n    assert deny()\n\n\n"
                       "def test_other():\n    pass\n"}, "split\n\nAuthor-agent: agent-writer")
    done = check(repo)
    assert done.returncode == 1, done.stderr
    assert f"{target}: test_denied moved here" in done.stderr, done.stderr
    assert f"{target}: added {MARK}" in done.stderr, done.stderr
    attest(repo)
    assert check(repo).returncode == 0


def holds_an_assertion(source: str) -> bool:
    """Read from the syntax tree, so this does not rest on the check's own pattern."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Raise) and node.exc is not None and "AssertionError(" in ast.unparse(node.exc):
            return True
        if isinstance(node, ast.Call) and ast.unparse(node.func) in ("pytest.fail", "pytest.raises"):
            return True
    return False


def test_every_helper_file_of_this_repository_that_holds_an_assertion_is_covered() -> None:
    hook = load()
    helpers = {p.relative_to(REPO).as_posix(): p.read_text(encoding="utf-8")
               for p in (REPO / "tests").rglob("*.py") if not p.name.startswith("test_")}
    holding = {path: text for path, text in helpers.items() if holds_an_assertion(text)}
    assert {"tests/kit/subagent_scene.py", "tests/conftest.py"} <= holding.keys()
    assert [path for path, text in sorted(holding.items()) if not hook.guarded(path, text)] == []
