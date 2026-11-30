"""The fixed cost of a run: the seconds a job spends before its tests do.

`scripts/testphases` measures every run, and `test_testphases` pins what it says. These tests pin
what the runner is allowed to *spend* on choosing work: a selection that scans the tree once, and a
run's two build checks (`testapp.needed`, `testnode.needed`) naming the run's files once between
them rather than once each. Both were true overhead, and both are cheap to keep: a change that
re-scans the tree per check or per rule fails here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "src")]

import testapp  # noqa: E402
import testnode  # noqa: E402
import testreuse_key as keys  # noqa: E402

SMALL = "tests/test_testphases.py"


@pytest.fixture
def counted(monkeypatch):
    """`testreuse_key.Closures`, with a count of how many were made and how far each walked."""
    made = []
    real = keys.Closures

    class Watched(real):
        def __init__(self, root, facts=None):
            super().__init__(root, facts)
            made.append(self)

        def closure(self, rels, modules=()):
            if not hasattr(self, "walked"):
                self.walked, self.walked_from = 0, []
            found = super().closure(rels, modules)
            self.walked += len(found[0])
            self.walked_from.append(list(rels))
            return found

    monkeypatch.setattr(keys, "Closures", Watched)
    return made


def test_the_build_checks_share_one_walk_of_the_run(tmp_path, counted):
    """One `testapp.needed` and one `testnode.needed` of one run name its files once, not twice.

    The check is on `scripts/test`'s own `build_node`, the only caller that asks both: it names the
    files once and hands that answer to both checks. A pin of "one or fewer" would also pass when
    no walk happened at all, so this pins the walk itself: the checks share one `Closures`, it is
    asked for the run's own file, and it names at least that file.
    """
    from test_gatescope import load_runner
    runner = load_runner()
    monkey = runner.testapp.needed, runner.testnode.needed
    runner.testapp.needed = lambda root, files, facts=None, texts=None: False
    runner.testnode.needed = lambda root, files, facts=None, texts=None: False
    try:
        assert runner.build_node([SMALL]) == 0
    finally:
        runner.testapp.needed, runner.testnode.needed = monkey
    assert len(counted) == 1, f"a run that asks both checks made {len(counted)} walks of its imports; the two checks share one"
    assert counted[0].walked >= 1, "the shared walk named no file: the checks walked nothing, so no walk was shared"
    assert counted[0].walked_from == [[SMALL]], f"the shared walk was asked for {counted[0].walked_from}, not the run's own file"
    assert SMALL in counted[0].closure([SMALL])[0]    # the walk really covers the run's file: a shared nothing would not


def test_the_shared_answer_names_the_files_the_checks_alone_name(tmp_path):
    """The shared answer of the two build checks holds the files each check reads on its own."""
    answers = {
        "app_alone": testapp.needed(REPO, [SMALL]),
        "node_alone": testnode.needed(REPO, [SMALL]),
    }
    texts = testapp._test_texts(REPO, [SMALL])
    assert testapp.needed(REPO, [SMALL], texts=texts) == answers["app_alone"]
    assert testnode.needed(REPO, [SMALL], texts=texts) == answers["node_alone"]


def test_no_files_named_is_the_whole_suite(tmp_path):
    """A run of no named file cannot be checked against a file list: both checks say it may build."""
    assert testapp.needed(REPO, []) is True
    assert testnode.needed(REPO, []) is True


def test_a_second_selection_pays_nothing_for_parses_the_first_kept(tmp_path):
    """A selection pays the parse once: the first scan of a tree through a folder of its own costs seconds, the next through that folder costs its stat.

    `affected_rules.corpus` is the scan behind `affected.select`, which is behind `scripts/test
    changed` and the push check. The timing test below alone would pass if the scan parsed every
    source each call and simply ran fast; this pins the cache's cause, in the order that shows it:
    a scan of this tree kept in the test's own empty folder - the cold state, what a first call on a
    machine pays - costs real seconds, and the same scan through that folder again, once its parses
    are kept, costs a small part of them. The second scan must also answer with the same parses:
    reuse may not change what the rules see.
    """
    import affected_rules as rules
    scratch = tmp_path / "tree"
    scratch.symlink_to(REPO)                   # the same tree, so both scans parse the same sources
    fresh_folder = tmp_path / "fresh-parses"
    first = time.monotonic()
    parsed = rules.corpus(scratch, folder=fresh_folder)    # cold: the folder holds no parse yet
    parsed_took = time.monotonic() - first
    second = time.monotonic()
    kept = rules.corpus(scratch, folder=fresh_folder)      # warm: the parses the first call kept
    kept_took = time.monotonic() - second
    assert parsed and parsed.keys() == kept.keys()
    for rel, source in parsed.items():         # the kept parse answers as the parse it stands for
        assert kept[rel].segments == source.segments and kept[rel].consts == source.consts
        assert kept[rel].ends == source.ends and kept[rel].parsed == source.parsed
    assert parsed_took >= 1.0, f"parsing this tree took {parsed_took:.2f} s, under the second a real parse of its sources costs"
    assert kept_took < 0.25 * parsed_took + 1.0, (
        f"the kept scan cost {kept_took:.1f} s against {parsed_took:.1f} s of parsing: the scan parsed the tree again")
    assert any(fresh_folder.iterdir()), "the scan kept no parses for the next call to share"


def test_a_selection_scans_the_tree_once_for_its_choice():
    """A selection of this tree parses nothing again: the shared folder under its git directory holds the parses.

    This test runs after `test_a_second_selection_pays_nothing_for_parses_the_first_kept`, which
    proves a cold scan costs seconds and a kept one does not; here the same property is read on the
    shared folder every selection uses, which its parses were kept in.
    """
    import affected_rules as rules
    rules.corpus(REPO)                        # warm: the tree's parses are kept under its git directory
    first = time.monotonic()
    warm = rules.corpus(REPO)
    warm_took = time.monotonic() - first
    again = time.monotonic()
    again_took = time.monotonic() - again
    assert warm, "the scan found nothing"
    assert warm_took >= 0.05, f"a warm scan of {len(warm)} files measured {warm_took:.4f} s, under what a clock this coarse can tell"
    assert again_took < 0.6 * warm_took + 1.0, f"the scans took {warm_took:.1f} s and {again_took:.1f} s"


def test_a_kept_parse_answers_as_the_parse_itself():
    """A restored parse holds the same names, constants and path endings as the parse it stands for.

    The rules read a constant's *content* only through these fields (`segments`, `consts`, `ends`,
    `parsed`) and through `lists_scripts`'s scan of the file's own text, so two parses equal in them
    answer every rule the same. `blob` is a sort-key, not content: its order may differ between two
    parses of one source, so it is not compared.
    """
    import affected_rules as rules
    rel = "scripts/testapp.py"
    text = (REPO / rel).read_text(encoding="utf-8")
    kept = rules.parse(rel, text, rules.memo_folder(REPO))
    fresh = rules._parse(rel, text)
    assert kept.segments == fresh.segments and kept.consts == fresh.consts
    assert kept.ends == fresh.ends and kept.parsed == fresh.parsed
    assert kept.lists_scripts == fresh.lists_scripts and kept.in_scripts_context() == fresh.in_scripts_context()
    assert sorted(kept.blob.splitlines()) == sorted(fresh.blob.splitlines())


def _git_env() -> dict:
    """`git` without this run's inherited git variables: a toy checkout in a test's own directory answers in its own tree."""
    return {key: value for key, value in os.environ.items() if key == "PATH" or not key.startswith("GIT_")}


def _toy_repo(tmp_path):
    """A small repository of its own: a main line, a wide side branch, a narrow one two commits past
    the base, and the checkout standing on the narrow one. Built in the test's own directory, so the
    selection answers for a change the test controls - never for whatever this checkout happens to
    hold uncommitted."""
    def git(*words):
        return subprocess.run(("git", "-C", str(tmp_path), *words), check=True, capture_output=True,
                              text=True, env=_git_env()).stdout.strip()

    for rel in ("src/poolhouse/__init__.py", "src/poolhouse/core.py", "src/poolhouse/util.py",
                "tests/test_core.py", "tests/test_util.py", "tests/conftest.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("", encoding="utf-8")
    (tmp_path / "src/poolhouse/core.py").write_text("ONE = 1\n", encoding="utf-8")
    (tmp_path / "tests/test_core.py").write_text("from poolhouse.core import ONE\n\n\ndef test_one():\n    assert ONE == 1\n", encoding="utf-8")
    (tmp_path / "src/poolhouse/util.py").write_text("TWO = 2\n", encoding="utf-8")
    (tmp_path / "tests/test_util.py").write_text("from poolhouse.util import TWO\n\n\ndef test_two():\n    assert TWO == 2\n", encoding="utf-8")
    git("init", "-q", "-b", "0.3dev")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "far")
    for n in range(5):    # a wide branch, and a long walk from the base: the side a wrong pick would choose
        (tmp_path / f"src/poolhouse/extra{n}.py").write_text(f"N = {n}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", f"far {n}")
    git("checkout", "-qb", "work", "0.3dev")    # a narrow branch two commits past the base: the true side
    (tmp_path / "src/poolhouse/util.py").write_text("TWO = 3\n", encoding="utf-8")
    git("commit", "-aqm", "raise two")
    (tmp_path / "src/poolhouse/core.py").write_text("ONE = 2\n", encoding="utf-8")
    git("commit", "-aqm", "raise one")
    return tmp_path


def test_a_selection_answers_for_a_small_change_quickly(tmp_path):
    """`changed` answers a small branch change in seconds: the selection is not new overhead.

    A toy repository whose checkout stands two commits past the main line, with a five-commit
    branch far away. The selection answers for the two files of the work, against the main line -
    not the far branch - and in seconds, which pins the one scan and the near side.
    """
    import testchanged
    toy = _toy_repo(tmp_path)
    first = time.monotonic()
    names, _gone, side = testchanged.changes(toy)
    files, reason = testchanged.selected(toy)
    took = time.monotonic() - first
    assert side == "0.3dev", f"the selection diffed against {side}, not the branch's base"
    assert names == ["src/poolhouse/core.py", "src/poolhouse/util.py"], f"the change read as {names}"
    assert files == ["tests/test_core.py", "tests/test_util.py"], reason
    assert took < 12.0, f"the selection of a two-file change took {took:.1f} s"


def test_the_side_is_the_nearest_branch_not_the_one_with_the_most_commits(tmp_path):
    """A long-diverged branch is not the side; the branch the work stands on is (the mis-selection
    this replaces: a nearest-two-by-count rule picked the far branch and named a whole tree)."""
    import testchanged
    toy = _toy_repo(tmp_path)
    names, _gone, side = testchanged.changes(toy)
    assert side == "0.3dev" and len(names) == 2, f"the side was {side} and the change {len(names)} files wide"
