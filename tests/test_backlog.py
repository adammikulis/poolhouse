"""Backlog jobs: their place comes from the backlog, each is checked against the tree, sized from it, briefed with the project's rules and split."""

from __future__ import annotations

from pathlib import Path

import pytest
from backlog_kit import project, spec

from poolhouse import backlog, backlog_ledger

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def root(tmp_path):
    return project(tmp_path / "project")


def wrong(root: Path, ident: str) -> str:
    return " | ".join(backlog.problems(root).get(ident, []))


def test_a_jobs_place_is_its_rows_tier_and_step_and_a_paused_or_later_tier_is_paused(root):
    spec(root, "later-step", step=2)
    spec(root, "paused-job", row="A paused row", write='["left.txt"]', check="test ! -e left.txt")
    spec(root, "first-step", step=1)
    assert [each.id for each in backlog.ordered(root)] == ["first-step", "later-step", "paused-job"]
    found = {row.item: row.paused for row in backlog.pending(root)}
    assert found == {"Make the junk go away, one step at a time": False, "A paused row about leftovers": True}
    assert backlog.rows("## 6. Later\n\n| Item | Where |\n|---|---|\n| Someday | x |\n")[0].paused
    assert backlog.problems(root) == {}


def test_every_job_of_this_repository_names_one_row_of_its_backlog():
    found, broken = backlog.load(REPO)
    rows = backlog.pending(REPO)
    assert broken == {}
    assert [each.id for each in found if backlog.row_of(each, rows) is None] == []


def test_no_job_of_this_repository_writes_what_judges_it_or_verifies_the_runtime():
    judges = ("scripts/", "src/poolhouse/runtime", "src/poolhouse/fleet/runtime_")
    assert [(spec.id, path) for spec in backlog.load(REPO)[0] for path in (*spec.write, *spec.creates)
            if path.startswith(judges) or path.endswith("conftest.py")] == []


@pytest.mark.parametrize(("fields", "said"), [
    ({"row": "No such row"}, "begins no one row"),
    ({"write": '["src/poolhouse/guard/secrets.py"]', "creates": '["src/poolhouse/guard/secrets.py"]'}, "not for the local model"),
    ({"write": '["AGENTS.md"]'}, "not for the local model"),
    ({"write": '["scripts/test"]', "creates": '["scripts/test"]'}, "not for the local model"),
    ({"write": '["tests/web/conftest.py"]', "creates": '["tests/web/conftest.py"]'}, "not for the local model"),
    ({"write": '["pyproject.toml"]', "creates": '["pyproject.toml"]'}, "not for the local model"),
    ({"write": '["src/poolhouse/runtime_store.py"]', "creates": '["src/poolhouse/runtime_store.py"]'}, "not for the local model"),
    ({"write": '["src/poolhouse/backlog_run.py"]', "creates": '["src/poolhouse/backlog_run.py"]'}, "not for the local model"),
    ({"write": '["junk.txt"]', "creates": '["docs/jobs/other-job.toml"]'}, "not for the local model"),
    ({"write": '["missing.py"]'}, "does not exist"),
    ({"check": "test ! -e gone.txt"}, "already holds"),
    ({"check": "pytest tests/test_x.py"}, "a check is"),
    ({"check": "poolhouse test all tests/test_x.py"}, "does not exist"),
    ({"after": '["no-such-job"]'}, "no job"),
    ({"read": '["junk.txt:5-9"]'}, "lines are first-last"),
])
def test_a_job_that_does_not_hold_against_the_tree_is_refused_with_why(root, fields, said):
    spec(root, "bad-job", **fields)
    assert said in wrong(root, "bad-job")


def test_a_check_naming_a_test_that_is_not_defined_is_refused(root):
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text("def test_one(): pass\n", encoding="utf-8")
    spec(root, "bad-job", check="poolhouse test all tests/test_x.py::test_two")
    assert "is not defined" in wrong(root, "bad-job")


@pytest.mark.parametrize(("text", "listed"), [
    ("def test_one(workspace_node): pass\npytest_plugins = ['node_kit']\n", ""),
    ("def test_one(): pass\n", "test_x.py\n"),
], ids=["starts a node", "starts a sandbox of its own"])
def test_a_check_of_a_test_that_starts_a_node_or_a_sandbox_is_a_job(root, text, listed):
    """An agent job's `poolhouse test` runs as the account's other agents run it, so a test that starts a node or a sandbox of its own is a check."""
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text(text, encoding="utf-8")
    (root / "tests" / "seatbelt-modules.txt").write_text(listed, encoding="utf-8")
    spec(root, "good-job", check="poolhouse test all tests/test_x.py")
    assert "good-job" not in backlog.problems(root), backlog.problems(root)


def test_every_test_module_of_this_repository_is_a_check_a_job_may_name():
    """The gate of the owner's order "It needs to be able to run all tests": no module of the tree is refused as an agent job's check for what it
    needs of the computer, since its `poolhouse test` runs with no sandbox. A module a new rule refuses is named here."""
    modules = sorted(path.relative_to(REPO).as_posix() for path in (REPO / "tests").rglob("test_*.py"))
    held = backlog.Spec("every-module", "t", "r", "t", "poolhouse test all " + " ".join(modules), ("junk.txt",))
    assert len(modules) > 1000 and backlog._check_problems(REPO, held) == []


def test_a_job_that_waits_for_itself_is_refused(root):
    spec(root, "one-job", after='["two-job"]')
    spec(root, "two-job", after='["one-job"]')
    assert "leads back" in wrong(root, "one-job")


def test_a_brief_says_how_to_reach_the_lead_quotes_the_rules_as_they_are_now_and_removes_what_it_lands(root):
    spec(root, "junk-job", closes=True)
    spec(root, "next-job", row="A paused row", after='["junk-job"]', write='["left.txt"]', check="test ! -e left.txt")
    found = next(each for each in backlog.load(root)[0] if each.id == "junk-job")
    said = backlog.brief(root, found, "lead-main", ["wrong: the file was kept"])
    for part in ("Your lead is lead-main", "lead_ask(question)", "lead_note(text)", "lead_remember(fact)", "test ! -e junk.txt",
                 "- **Fail first.** (as this project says it).", "fail-first: <test id>", "pull request work\nare lead-main's",
                 "wrong: the file was kept", "delete docs/jobs/junk-job.toml", "docs/jobs/next-job.toml",
                 "delete the row of HANDOFF.md that begins \"Make the junk go away\""):
        assert part in said, part
    (root / "AGENTS.md").write_text("- Another rule altogether.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="has no rule that begins"):
        backlog.brief(root, found, "lead-main")
    assert "has no rule that begins" in wrong(root, "rules")


def test_splitting_a_job_makes_one_for_each_test_selector_in_a_chain_and_moves_what_waited(root):
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text("def test_one(): pass\ndef test_two(): pass\n", encoding="utf-8")
    spec(root, "big-job", check="poolhouse test all tests/test_x.py::test_one tests/test_x.py::test_two && test ! -e junk.txt", closes=True)
    spec(root, "waiting-job", after='["big-job"]')
    assert backlog.split(root, "big-job") == ["big-job-1", "big-job-2"]
    made = {each.id: each for each in backlog.load(root)[0]}
    assert sorted(made) == ["big-job-1", "big-job-2", "waiting-job"]
    assert made["big-job-1"].check == "poolhouse test all tests/test_x.py::test_one" and not made["big-job-1"].closes
    assert made["big-job-2"].after == ("big-job-1",) and made["big-job-2"].check.endswith("test_two && test ! -e junk.txt")
    assert made["waiting-job"].after == ("big-job-2",) and backlog.problems(root) == {}
    with pytest.raises(ValueError, match="by hand"):
        backlog.split(root, "waiting-job")


def test_the_runner_keeps_its_ledger_under_the_backlog_folder():
    assert backlog_ledger.folder().name == "backlog"
