"""scripts/lead-review on a branch that is behind the development branch: accepted when no path changed on both sides and the branch changes
only plain tests that nothing pins and plain documents; development must be merged in first for anything else (scripts/review_scope.py).
A real node, a real git repository and the script as a child process; `gh` answers canned replies (tests/github_support.py)."""

from __future__ import annotations

import sys

import pytest
import test_lead_review as base
from git_world import DEV, ROOT
from github_support import compare

sys.path.insert(0, str(ROOT / "scripts"))
import review_scope

pytest_plugins = ["node_kit", "test_lead_review"]  # the second is the `world` fixture


def behind(world, mine, theirs=("docs/z.md",), by=3):
    """The branch changes ``mine``; development changed ``theirs`` since it left, and the branch is ``by`` commits behind."""
    compare(world.tmp_path, DEV, world.head, files=mine, behind_by=by)
    compare(world.tmp_path, "b" * 40, DEV, files=theirs)


def test_a_branch_behind_development_that_changes_plain_tests_and_documents_is_accepted(world):
    behind(world, ["docs/a.md", "tests/test_plain_thing.py"])
    done = base.run(world, world.lead)
    assert done.returncode == 0, done.stderr


def test_a_branch_that_is_not_behind_is_judged_on_nothing_but_the_review(world):
    compare(world.tmp_path, DEV, world.head, files=["src/poolhouse/authority.py"], behind_by=0)
    assert base.run(world, world.lead).returncode == 0


def test_a_path_changed_on_both_sides_is_refused_until_development_is_merged_in(world):
    behind(world, ["docs/a.md"], theirs=["docs/a.md"])
    done = base.run(world, world.lead)
    assert done.returncode == 1 and "merge development into it" in done.stderr and "docs/a.md" in done.stderr
    assert world.writes() == []


def test_a_renamed_file_counts_under_both_names(world):
    behind(world, [("docs/new.md", "docs/old.md")], theirs=["docs/old.md"])
    assert base.run(world, world.lead).returncode == 1


def test_a_comparison_gh_cannot_make_refuses_the_accept(world):
    behind(world, ["docs/a.md"])
    (world.tmp_path / "replies" / next(p.name for p in (world.tmp_path / "replies").iterdir() if "compare" in p.name)).unlink()
    done = base.run(world, world.lead)
    assert done.returncode == 1 and "could not compare" in done.stderr
    assert world.writes() == []


def test_a_reject_is_not_held_up_by_a_branch_that_is_behind(world):
    behind(world, ["src/poolhouse/authority.py"], by=9)
    assert base.run(world, world.lead, "reject").returncode == 0


@pytest.mark.parametrize("side", ["branch", "development"])
def test_a_comparison_that_fills_the_most_github_lists_is_refused_on_either_side(world, side):
    """GitHub lists 300 files alphabetically, so 300 documents sorting first can hide `src/poolhouse/isolation/`."""
    many = [f"docs/{i:03}.md" for i in range(review_scope.TOO_MANY)]
    behind(world, many if side == "branch" else ["docs/a.md"], theirs=many if side == "development" else ["docs/z.md"], by=5)
    done = base.run(world, world.lead)
    assert done.returncode == 1 and "not known whole" in done.stderr, done.stderr
    assert world.writes() == []


PINNED = review_scope.pinned_tests(ROOT)


@pytest.mark.parametrize("path", [
    "src/poolhouse/isolation/launch.py", "src/poolhouse/authority.py", "src/poolhouse/workspace/landing.py",
    "src/poolhouse/workspace/release_check.py", "src/poolhouse/devbranch.py", "src/poolhouse/node_signing.py", "src/poolhouse/node_key.py",
    "src/poolhouse/serverkeys.py", "src/poolhouse/decide/guards/x.py", "src/poolhouse/agent_job_guard.py", "src/poolhouse/harnesshook.py",
    "src/poolhouse/redteam/x.py", "src/poolhouse/anything_new.py", "contracts/x.json", "scripts/hooks/pre-push", "scripts/release-key",
    "scripts/github-protection-apply", "scripts/testrun.py", "scripts/dev-branch-rule", "AGENTS.md", "CLAUDE.md", "pyproject.toml",
    ".github/workflows/ci.yml", "app/poolhouse-node/src/lib.rs",
    # tests that are not plain: helpers conftest.py imports, plugins, nested folders
    "tests/memory_keys.py", "tests/web_site.py", "tests/foreign_writers.py", "tests/confinement.py", "tests/taint_session.py",
    "tests/extras.py", "tests/pool_check/test_x.py", "tests/pool_check/helper.py", "tests/test_sub/x.py", "tests/__init__.py",
    "tests/Conftest.py", "tests/github_support.py", "tests/git_world.py", "tests/node_kit.py",
    # tests that guard, in or out of the names the weakened-assertions check watches
    "tests/test_x_guard.py", "tests/test_GUARD_x.py", "tests/test_net_untrusted.py", "tests/test_taint_flows.py", "tests/test_studio_security.py",
    "tests/test_remote_transport_attacks.py", "tests/test_supply_chain_pins.py", "tests/test_leak_check.py",
    "tests/test_real_state_write_denied.py", "tests/test_no_real_keychain.py", "tests/test_serve_no_bypass.py", "tests/test_http_trust.py",
    "tests/test_protected_mentions.py", "tests/test_github_protection.py", "tests/test_release_workflows.py", "tests/test_ci_runs_the_gate.py",
    # documents: nested, or read by hooks, tests and agents as rules
    "docs/sub/x.md", "docs/redteam/findings.md", "docs/security.md", "docs/keystore.md", "docs/redteam.md", "docs/glossary.md",
    "docs/agent-policy.md", "docs/AGENTS.md", "docs/gates.md", "docs/data.json", "Docs/b.md"])
def test_a_behind_branch_changing_anything_else_needs_development_merged_in(path):
    assert review_scope.stale_refusal(2, ["docs/a.md", path], ["docs/z.md"], pinned=PINNED), path


def test_the_tests_the_workflows_the_scripts_and_conftest_name_are_never_accepted_behind():
    """Derived from the tree, so a test that a workflow or gate starts to name is refused without a list to keep."""
    named = sorted(p.name for p in (ROOT / "tests").glob("test_*.py") if p.stem in PINNED or any(p.stem.startswith(x) for x in PINNED if x.endswith("_")))
    assert {"test_publication_oracle.py", "test_publication_rule.py", "test_asking_is_the_same_asking.py"} <= set(named)
    assert [n for n in named if not review_scope.stale_refusal(1, [f"tests/{n}"], [], pinned=PINNED)] == []


def test_a_plain_test_and_a_plain_document_nothing_names_are_accepted_behind():
    assert not review_scope.stale_refusal(2, ["docs/a.md", "tests/test_plain_thing.py"], ["docs/z.md"], pinned=PINNED)
    assert not review_scope.stale_refusal(0, ["src/poolhouse/authority.py"], ["src/poolhouse/authority.py"], pinned=PINNED)
