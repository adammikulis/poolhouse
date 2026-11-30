"""`scripts/test changed`: the tests of a change, chosen by the runner for whoever runs it.

The toy repository of `test_affected_scripts` gives the rules; these tests add the parts the
selection needs: a git history to diff against, the `--brief`/`--why` answers, the fall-back that
takes the whole tier when the rules cannot place the change, and the closing line that says what a
chosen run did.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "src")]

import affected  # noqa: E402
import testchanged  # noqa: E402
import testscope  # noqa: E402
from testchanged_choice import chose, explain  # noqa: E402

FILES = {
    "src/poolhouse/__init__.py": "",
    "src/poolhouse/core.py": "ONE = 1\n",
    "src/poolhouse/util.py": "TWO = 2\n",
    "tests/test_core.py": "from poolhouse.core import ONE\n\n\ndef test_one():\n    assert ONE == 1\n",
    "tests/test_util.py": "from poolhouse.util import TWO\n\n\ndef test_two():\n    assert TWO == 2\n",
    "tests/test_unrelated.py": "def test_it():\n    assert 'test' == 'test'\n",
    "tests/conftest.py": "",
    "README.md": "nothing\n",
}


def _git_env() -> dict:
    """`git` without this run's inherited git variables: a toy checkout in a test's own directory answers in its own tree."""
    return {key: value for key, value in os.environ.items() if key == "PATH" or not key.startswith("GIT_")}


@pytest.fixture
def toy(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    def git(*words: str) -> str:
        return subprocess.run(("git", "-C", str(tmp_path), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()
    git("init", "-q", "-b", "development")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")
    for rel in FILES:
        git("add", rel)
    git("commit", "-qm", "base")
    return tmp_path


def test_the_files_a_changed_module_reaches(toy):
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    files, reason = testchanged.selected(toy)
    assert files == ["tests/test_core.py"], reason


def test_a_change_in_the_working_copy_alone_is_seen(toy):
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    names, gone, _side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"] and not gone


def test_committed_changes_are_seen_against_the_branch(toy):
    subprocess.run(("git", "-C", str(toy), "checkout", "-qb", "work"), check=True, env=_git_env(), capture_output=True)
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    subprocess.run(("git", "-C", str(toy), "commit", "-aqm", "raise two"), check=True, env=_git_env(), capture_output=True)
    names, _, side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"] and side == "development"
    assert testchanged.selected(toy)[0] == ["tests/test_util.py"]


def test_nothing_changed_selects_nothing(toy):
    files, reason = testchanged.selected(toy)
    assert files == [] and reason == "nothing changed"


def test_a_change_no_rule_places_lets_the_run_take_the_whole_tier(toy):
    (toy / "confusing.dat").write_text("data\n", encoding="utf-8")
    files, reason = testchanged.selected(toy)
    assert files == [] and reason == "a changed file no rule can place"


def test_a_deleted_module_selects_the_test_that_named_it(toy):
    (toy / "src/poolhouse/core.py").unlink()
    subprocess.run(("git", "-C", str(toy), "add", "-A"), check=True, env=_git_env(), capture_output=True)
    _, gone, _ = testchanged.changes(toy)
    assert gone == frozenset({"src/poolhouse/core.py"})
    files, _ = testchanged.selected(toy)
    assert files == ["tests/test_core.py"]      # the test that imports it names it: the rules place that deletion


def test_a_deletion_no_test_names_also_selects_the_structural_guards(toy):
    (toy / "tests/test_layers.py").write_text("def test_layers():\n    assert 1\n", encoding="utf-8")
    (toy / "tests/test_util.py").unlink()
    subprocess.run(("git", "-C", str(toy), "add", "-A"), check=True, env=_git_env(), capture_output=True)
    files, _ = testchanged.selected(toy)
    assert files == ["tests/test_layers.py"]     # nothing names the deleted module: the wiring guards decide
    assert testchanged.selected(toy, tell=lambda line: None)[1] == "the rules placed every change"


def test_a_moved_module_selects_the_test_that_imported_its_old_name(toy):
    (toy / "src/poolhouse/core.py").rename(toy / "src/poolhouse/kept.py")
    subprocess.run(("git", "-C", str(toy), "add", "-A"), check=True, env=_git_env(), capture_output=True)
    _, gone, _ = testchanged.changes(toy)
    assert gone == frozenset({"src/poolhouse/core.py"})
    files, _ = testchanged.selected(toy)
    assert "tests/test_core.py" in files and "tests/test_layers.py" not in files     # the toy holds no guard files


def test_a_side_ahead_of_the_work_is_asked_from_its_fork_not_its_tip(toy):
    """A side that grew beside the checkout is asked from the fork the work began at, not from its
    own tip: the diff answers with the checkout's work above the fork, and the side's own commits -
    which the checkout never carried - lie below the fork, out of the answer. `development` here
    stands two commits ahead of `work`, which branched from the base; the selection names the
    branch's one file, not the side's two."""
    def git(*words):
        return subprocess.run(("git", "-C", str(toy), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()
    git("checkout", "-qb", "work")
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    git("commit", "-aqm", "raise two")
    git("checkout", "-q", "development")
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    git("commit", "-aqm", "raise one")
    (toy / "README.md").write_text("notes\n", encoding="utf-8")
    git("commit", "-aqm", "write notes")
    git("checkout", "-q", "work")
    names, _, side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"], f"{names} against {side}"    # not the two files development moved
    assert testchanged.selected(toy)[0] == ["tests/test_util.py"]


def test_a_sibling_side_is_never_asked_as_a_base(toy):
    """The answer stays the checkout's own work however the branches are drawn: here a `sibling`
    moved one file beside `work` from the same base, and the merge brought it into HEAD; the
    selection still names only `work`'s one file, and no side's drift is added to it."""
    def git(*words):
        return subprocess.run(("git", "-C", str(toy), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()
    git("checkout", "-qb", "sibling")
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    git("commit", "-aqm", "raise one")
    git("checkout", "-q", "development")
    git("merge", "-q", "--no-edit", "sibling")    # the main line, and the work's line, both carry it
    git("checkout", "-qb", "work")
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    git("commit", "-aqm", "raise two")
    names, _, side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"], f"{names} against {side}"    # not the sibling's core.py
    assert testchanged.selected(toy)[0] == ["tests/test_util.py"]


def test_an_unreadable_side_distance_asks_that_side_last(toy, monkeypatch):
    """A git that answers a side's distance in a shape the runner cannot read never ends the selection.

    `rev-list --left-right --count ...<tip> HEAD` answers `0\t5` - the side's own commits, then HEAD's
    above the fork - and only the second number is a distance. A number read off such a line (or off
    any other two-word answer) once crashed the selection with
    `ValueError: invalid literal for int() with base 10: '2\\t1'`. An unreadable distance ranks the
    side last, where its answer widens the run rather than losing its tests.
    """
    assert testchanged._two_counts("2\t1") == (2, 1)        # a left/right count: both numbers, never one line
    assert testchanged._two_counts("2\t1\t3") is None        # three fields answer no side
    assert testchanged._two_counts("not a count") is None
    real = affected.lines

    def lines(root, *args):
        if args[:1] == ("rev-list",) and "--count" in args:
            return ["nonsense", "nonsense"]    # the batch that measures the sides answers a shape that is no count
        return real(root, *args)

    monkeypatch.setattr(affected, "lines", lines)
    subprocess.run(("git", "-C", str(toy), "checkout", "-qb", "work"), check=True, env=_git_env(), capture_output=True)
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    subprocess.run(("git", "-C", str(toy), "commit", "-aqm", "raise two"), check=True, env=_git_env(), capture_output=True)
    names, _, side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"], f"{names} against {side}"
    assert testchanged.selected(toy)[0] == ["tests/test_util.py"]


def test_a_side_s_own_commit_count_is_never_its_distance(toy):
    """A side that grew its own commits beside the work is asked from its fork, not ranked by them.

    `development` stands one commit past the fork `work` began from, and `work` one commit of its
    own. The distance that orders the sides is HEAD's commits above the fork, so `development` is
    asked first and its own moved file never enters the answer.
    """
    def git(*words):
        return subprocess.run(("git", "-C", str(toy), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()
    git("checkout", "-qb", "work")
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    git("commit", "-aqm", "raise two")
    git("checkout", "-q", "development")
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    git("commit", "-aqm", "raise one")
    git("checkout", "-q", "work")
    names, _, side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"], f"{names} against {side}"
    assert testchanged.selected(toy)[0] == ["tests/test_util.py"]


def test_the_arguments_of_a_chosen_run_name_the_files_not_the_word(toy):
    words = testchanged.arguments(["changed", "-n", "1", "--brief"], ["tests/test_core.py"])
    assert words == ["-n", "1", "tests/test_core.py"]


def test_the_base_is_dropped_from_a_run_but_names_the_choice(toy):
    subprocess.run(("git", "-C", str(toy), "checkout", "-qb", "work"), check=True, env=_git_env(), capture_output=True)
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    subprocess.run(("git", "-C", str(toy), "commit", "-aqm", "raise two"), check=True, env=_git_env(), capture_output=True)
    words = testchanged.arguments(["changed", "--base", "development"], ["tests/test_util.py"])
    assert words == ["tests/test_util.py"]
    assert testchanged.changes(toy, "development")[2] == "development"


def test_a_base_named_sees_the_work_on_top_of_it_even_where_the_side_stands(toy):
    """A checkout standing at the side still answers for `--base SIDE`: the work is what lies on top.

    `quick --base` diffs the same way: the named side answers for itself, and a checkout that
    stands exactly where it stands is told there is nothing to run, rather than falling back to a
    working-copy diff of the same trees.
    """
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    subprocess.run(("git", "-C", str(toy), "commit", "-aqm", "raise two"), check=True, env=_git_env(), capture_output=True)
    names, _, side = testchanged.changes(toy, "HEAD~1")
    assert names == ["src/poolhouse/util.py"] and side == "HEAD~1"
    assert testchanged.selected(toy, base="HEAD~1")[0] == ["tests/test_util.py"]
    names, _, side = testchanged.changes(toy, "HEAD")    # the side stands exactly where the checkout stands
    assert names == [] and side == "HEAD"
    assert testchanged.selected(toy, base="HEAD")[1] == "nothing changed"
    (toy / "README.md").write_text("notes\n", encoding="utf-8")    # a working-copy change shows against HEAD too
    assert testchanged.changes(toy, "HEAD")[0] == ["README.md"]


def test_a_run_says_what_it_ran_and_what_it_cost():
    assert "2 test files passed in 12.0 s" in explain(0, 12.0, chosen=2)
    assert "FAILED" in explain(1, 3.0, chosen=1)
    assert "no test file was selected" in explain(0, 1.0, chosen=0)


def test_the_brief_answer_is_the_choice_or_the_reason():
    assert chose(["tests/a.py", "tests/b.py"], "why") == "tests/a.py\ntests/b.py"
    assert chose([], "nothing changed") == "nothing changed"


def test_a_selection_wider_than_the_tier_is_refused_to_an_agent(toy, monkeypatch, capsys):
    monkeypatch.setattr(testchanged, "LIMIT", 1)
    monkeypatch.setenv("POOLHOUSE_AGENT", "worker")
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    seen = []
    assert testchanged.run(["changed", "-n", "1"], toy, follow=seen.append) == 4
    shown = capsys.readouterr()
    assert "more than 1" in shown.err and "name the test files" in shown.err
    assert seen == []


def test_a_selection_wider_than_the_tier_takes_the_whole_tier_in_a_person_s_terminal(toy, monkeypatch, capsys):
    monkeypatch.setattr(testchanged, "LIMIT", 1)
    for name in testscope.AGENT_MARKERS:
        monkeypatch.delenv(name, raising=False)
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    seen = []
    assert testchanged.run(["changed", "-n", "1"], toy, follow=seen.append) == 0
    assert "more than 1" in capsys.readouterr().err
    assert seen == [["-n", "1"]]    # the tier, with no file named


def test_the_side_is_the_branch_the_history_was_made_from_when_no_development_exists(toy):
    """A repository whose main line is not named `development` answers the branch its work was made
    from, not the far main line, which would name the whole tree."""
    def git(*words):
        return subprocess.run(("git", "-C", str(toy), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()
    git("branch", "-m", "0.3dev")    # the main line, named nothing that a `development` would name
    git("checkout", "-qb", "work")
    (toy / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    git("commit", "-aqm", "raise two")
    names, _, side = testchanged.changes(toy)
    assert names == ["src/poolhouse/util.py"], f"{names} against {side}"
    assert testchanged.selected(toy)[0] == ["tests/test_util.py"]


def test_a_main_line_seen_only_as_a_remote_ref_is_a_side(toy, tmp_path):
    """A worker's fresh clone holds the main line as `origin/development` and no local branch: the
    selection asks that side from its fork, as it asks any other. A remote-tracking ref is not a
    second checkout to diff a whole tree for; its fork with HEAD answers with the work above it."""
    def git(*words, cwd=toy):
        return subprocess.run(("git", "-C", str(cwd), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()
    clone = tmp_path / "clone"
    subprocess.run(("git", "clone", "-q", str(toy), str(clone)), check=True, capture_output=True,
                   text=True, env=_git_env())
    git("config", "user.email", "test@example.com", cwd=clone)    # the clone answers for itself, not for a git identity inherited from the test's own environment
    git("config", "user.name", "Test", cwd=clone)
    git("config", "commit.gpgsign", "false", cwd=clone)
    git("checkout", "-qb", "work", cwd=clone)
    (clone / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    git("commit", "-aqm", "raise two", cwd=clone)
    git("branch", "-D", "development", cwd=clone)    # the clone sees the main line only as the remote ref a fetch left
    assert not [line for line in git("for-each-ref", "refs/heads", cwd=clone).splitlines()
                if line.endswith("refs/heads/development")]
    names, _, side = testchanged.changes(clone)
    assert names == ["src/poolhouse/util.py"], f"{names} against {side}"
    assert testchanged.selected(clone)[0] == ["tests/test_util.py"]


def test_a_chosen_run_hands_the_files_to_the_runner(toy, capsys):
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    seen = []

    def follow(argv):
        seen.append(list(argv))
        return 0

    assert testchanged.run(["changed"], toy, follow=follow) == 0
    assert seen == [["tests/test_core.py"]]


def test_a_run_of_the_choice_keeps_the_run_s_exit(toy):
    """A failed run ends the command failed: the selection never dresses a red tier as green."""
    (toy / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    assert testchanged.run(["changed"], toy, follow=lambda argv: 1) == 1


def test_an_agent_s_clean_tree_runs_nothing(toy, monkeypatch, capsys):
    """An agent's clean tree answers 0 without starting a run: there is no change for any test to answer for."""
    monkeypatch.setenv("POOLHOUSE_AGENT", "worker")
    seen = []
    assert testchanged.run(["changed"], toy, follow=seen.append) == 0
    assert seen == [] and "nothing changed" in capsys.readouterr().err


def test_a_person_s_clean_terminal_takes_the_tier(toy, monkeypatch, capsys):
    """A person's terminal on a clean tree runs the tier: the whole run is theirs to take, and nothing refuses it."""
    for name in testscope.AGENT_MARKERS:
        monkeypatch.delenv(name, raising=False)
    seen = []
    assert testchanged.run(["changed", "-n", "1"], toy, follow=seen.append) == 0
    assert seen == [["-n", "1"]] and "nothing changed" in capsys.readouterr().err


def test_an_unplaceable_change_runs_the_tier_arguments_unchanged(toy, capsys):
    (toy / "confusing.dat").write_text("data\n", encoding="utf-8")
    seen = []
    assert testchanged.run(["changed", "-n", "1"], toy, follow=seen.append) == 0
    assert seen == [["-n", "1"]]


def test_an_agent_whose_change_no_rule_places_is_refused_the_tier(toy, monkeypatch, capsys):
    monkeypatch.setenv("POOLHOUSE_AGENT", "worker")
    (toy / "confusing.dat").write_text("data\n", encoding="utf-8")
    seen = []
    assert testchanged.run(["changed"], toy, follow=seen.append) == 4
    assert seen == [] and "name the test files" in capsys.readouterr().err
