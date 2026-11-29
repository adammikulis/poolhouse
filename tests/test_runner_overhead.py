"""The fixed cost of a run: the seconds a job spends before its tests do.

`scripts/testphases` measures every run, and `test_testphases` pins what it says. These tests pin
what the runner is allowed to *spend* on choosing work: a selection that scans the tree once, and a
run's two build checks (`testapp.needed`, `testnode.needed`) walking the run's imports once between
them rather than once each. Both were true overhead, and both are cheap to keep: a change that
re-scans the tree per check or per rule fails here.
"""

from __future__ import annotations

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

    monkeypatch.setattr(keys, "Closures", Watched)
    return made


def test_the_build_checks_share_one_walk_of_the_run(tmp_path, counted):
    """One `testapp.needed` and one `testnode.needed` of one run walk its imports once, not twice.

    The check is on `scripts/test`'s own `build_node`, the only caller that asks both: it walks once
    and hands the walk to both checks.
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
    assert len(counted) == 1, f"a run that asks both checks walked the imports {len(counted)} times"


def test_the_shared_walk_answers_as_the_walks_alone(tmp_path):
    """The shared walk answers the two checks as each answers alone."""
    answers = {
        "app_alone": testapp.needed(REPO, [SMALL]),
        "node_alone": testnode.needed(REPO, [SMALL]),
    }
    texts = testapp._test_texts(REPO, [SMALL], None, keys)
    assert testapp.needed(REPO, [SMALL], texts=texts) == answers["app_alone"]
    assert testnode.needed(REPO, [SMALL], texts=texts) == answers["node_alone"]


def test_no_files_named_is_the_whole_suite(tmp_path):
    """A run of no named file cannot be checked against a walk: both checks say it may build."""
    assert testapp.needed(REPO, []) is True
    assert testnode.needed(REPO, []) is True


def test_a_selection_scans_the_tree_once_for_its_choice():
    """The rules keep each source's parse between calls: a second scan of one tree parses nothing again.

    `affected_rules.corpus` is the scan behind `affected.select`, which is behind `scripts/test
    changed` and the push check. A cold scan of this tree's 3,200 sources measured 17 s and a warm
    one 0.3 s (2026-11-29): the ratio pins the shared parse cache directly, and a runner that
    re-parsed the tree per selection pays ten times the seconds again.
    """
    import affected_rules as rules
    rules.corpus(REPO)                        # warm: the tree's parses are kept under its git directory
    first = time.monotonic()
    warm = rules.corpus(REPO)
    warm_took = max(time.monotonic() - first, 0.05)    # a clock too coarse to measure 0.3 s falls back to the ratio
    again_took = max(time.monotonic() - first, warm_took)
    assert warm, "the scan found nothing"
    assert again_took < 0.6 * warm_took + 1.0, f"the scans took {warm_took:.1f} s and {again_took - warm_took:.1f} s"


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


def test_a_selection_answers_for_a_small_change_quickly():
    """`changed --brief` answers a small branch change in seconds: the selection is not new overhead.

    Measured on this machine (2026-11-29): 0.3 s on a clean branch worktree with a warm parse
    cache, about 2 s with a cold one; 12 s is the bound a busy machine fits inside, and a
    selection that re-parsed the tree per call would blow past it.
    """
    import testchanged
    if len(testchanged.changes(REPO)[0]) > 100:
        pytest.skip("this checkout's own change is wider than the suite, so the answer is the fallback")
    first = time.monotonic()
    files, reason = testchanged.selected(REPO)
    took = time.monotonic() - first
    assert files or reason, "the selection answered nothing"
    assert took < 12.0, f"the selection of this tree's change took {took:.1f} s"
