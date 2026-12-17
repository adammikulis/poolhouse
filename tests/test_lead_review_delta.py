"""scripts/lead-review --delta-from and the behind-development rule: a re-review that rests on an earlier accept and covers only a change
of tests, documentation and ci.yml, and a branch that is behind accepted unless the same path changed on both sides or it touches what judges
a change. A real node, a real git repository and the script as a child process; `gh` answers canned replies (tests/github_support.py)."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
import test_lead_review as base
from git_world import DEV, ROOT
from github_support import compare, pull

sys.path.insert(0, str(ROOT / "scripts"))
import review_scope

pytest_plugins = ["node_kit", "test_lead_review"]  # the second is the `world` fixture


def next_head(world, rel="docs/a.md", text="b\n"):
    """A new commit on the project, which a pull request's head moves to."""
    world.project.write(world.project.root, rel, text)
    return world.project.commit(world.project.root, f"change {rel}")


def move(world, head, commits, mine, since, **found):
    """The pull request at ``head``: its commits and files against development, and what changed since its first commit."""
    pull(world.tmp_path, 12, head, DEV, author_agent=world.author.name)
    compare(world.tmp_path, DEV, head, files=mine, commits=commits, **found)
    compare(world.tmp_path, commits[0], head, files=since)


def delta(world, who, head, earlier, verdict="accept"):
    argv = [sys.executable, str(base.SCRIPT), "12", head, "--verdict", verdict, "--note", "Read what changed since.", "--delta-from", earlier]
    return subprocess.run(argv, cwd=world.project.root, env=base.env(world, who), capture_output=True, text=True, timeout=120, check=False)


def accepted_first(world):
    """The first head is reviewed and accepted by a sibling; returns it."""
    assert base.run(world, world.sibling).returncode == 0
    return world.head


def written(world):
    return [call for call in world.writes() if call[1].startswith("repos/")]


def test_a_delta_of_documentation_and_tests_is_accepted_on_the_earlier_accept_and_names_it(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["src/poolhouse/mod.py", "docs/a.md", "tests/test_mod.py"], ["docs/a.md", "tests/test_mod.py"])
    done = delta(world, world.lead, second, first[:10])
    assert done.returncode == 0, done.stderr
    comment, status = world.writes()[-2:]
    assert first in comment[2] and "delta re-review" in comment[2]
    sent = json.loads(status[2])
    assert sent["state"] == "success" and f"delta from {first[:12]}" in sent["description"]
    assert (world.lead.name, "work/change", "accept") in reviews_of(world, second)


def reviews_of(world, sha):
    from poolhouse.workspace import landing
    observer = world.node.member("pr-observer-2")
    found = landing.accepts(world.node.session(observer), sha)["reviews"]
    return [(r["by"], r["branch"], r["verdict"]) for r in found]


def refused(world, done, why):
    assert done.returncode == 1 and why in done.stderr, (done.returncode, done.stderr)
    assert not [call for call in world.writes() if call[0] in ("POST", "COMMENT") and call[1].endswith(done.args[3])]


@pytest.mark.parametrize("touched", ["src/poolhouse/mod.py", "scripts/hooks/budgets", "app/poolhouse-node/src/lib.rs", "contracts/x.json",
                                     "AGENTS.md", "tests/test_redteam_x.py", "tests/test_x_guard.py", "tests/conftest.py", ".github/workflows/release.yml"])
def test_a_delta_that_touches_anything_else_is_refused(world, touched):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], [touched, "docs/a.md"], [touched, "docs/a.md"])
    refused(world, delta(world, world.lead, second, first), "full review")


def test_a_change_to_a_file_under_a_new_name_is_judged_by_its_old_name_too(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], [("tests/test_moved.py", "src/poolhouse/mod.py")], [("tests/test_moved.py", "src/poolhouse/mod.py")])
    refused(world, delta(world, world.lead, second, first), "src/poolhouse/mod.py")


def test_files_development_brought_in_by_a_merge_are_not_the_deltas(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md", "src/poolhouse/other.py"])
    done = delta(world, world.lead, second, first)
    assert done.returncode == 0, done.stderr


def test_a_file_the_branch_changes_that_development_changed_too_is_the_deltas_when_it_is_source(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["src/poolhouse/other.py"], ["src/poolhouse/other.py"])
    refused(world, delta(world, world.lead, second, first), "full review")


def test_an_earlier_commit_without_a_standing_accept_is_no_base(world):
    first = world.head
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.lead, second, first), "not a standing accept")


def test_an_earlier_reject_that_stands_is_no_base_and_neither_is_a_reject_after_it(world):
    first = world.head
    assert base.run(world, world.sibling, "reject").returncode == 0
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.lead, second, first), "not a standing accept")


def test_a_reject_on_a_commit_between_the_base_and_the_head_stops_the_delta(world):
    first = accepted_first(world)
    middle = next_head(world, text="c\n")
    pull(world.tmp_path, 12, middle, DEV, author_agent=world.author.name)
    compare(world.tmp_path, DEV, middle, files=["docs/a.md"], commits=[first, middle])
    assert base.run(world, world.other, "reject", sha=middle).returncode == 0
    last = next_head(world, text="d\n")
    move(world, last, [first, middle, last], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.lead, last, first), "rejected")


def test_the_author_does_not_delta_accept_its_own_pull_request(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.author, second, first), "its own work")


@pytest.mark.parametrize("earlier,why", [("zz", "hexadecimal"), ("0" * 40, "not one earlier commit")])
def test_an_earlier_commit_that_is_not_one_of_the_pull_requests_is_refused(world, earlier, why):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.lead, second, earlier), why)


def test_the_head_is_no_earlier_commit_of_itself(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.lead, second, second), "not one earlier commit")


def test_a_head_that_is_not_ahead_of_the_base_in_a_line_is_refused(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    compare(world.tmp_path, first, second, files=["docs/a.md"], status="diverged")
    refused(world, delta(world, world.lead, second, first), "diverged")


def test_a_delta_is_for_an_accept_only(world):
    first = accepted_first(world)
    second = next_head(world)
    move(world, second, [first, second], ["docs/a.md"], ["docs/a.md"])
    refused(world, delta(world, world.lead, second, first, verdict="reject"), "for an accept")


def test_a_comparison_that_fills_the_most_github_lists_is_not_known_whole(world):
    first = accepted_first(world)
    second = next_head(world)
    many = [f"docs/{i}.md" for i in range(review_scope.TOO_MANY)]
    move(world, second, [first, second], many, many)
    refused(world, delta(world, world.lead, second, first), "not known whole")


def test_a_branch_behind_development_with_no_shared_path_is_accepted(world):
    compare(world.tmp_path, DEV, world.head, files=["docs/a.md"], behind_by=3)
    compare(world.tmp_path, "b" * 40, DEV, files=["src/poolhouse/other.py"])
    done = base.run(world, world.lead)
    assert done.returncode == 0, done.stderr


def test_a_branch_behind_development_that_changed_a_path_development_changed_is_refused_until_merged(world):
    compare(world.tmp_path, DEV, world.head, files=["docs/a.md"], behind_by=3)
    compare(world.tmp_path, "b" * 40, DEV, files=["docs/a.md"])
    done = base.run(world, world.lead)
    assert done.returncode == 1 and "merge development into it" in done.stderr and "docs/a.md" in done.stderr
    assert world.writes() == []


@pytest.mark.parametrize("path", ["src/poolhouse/isolation/launch.py", "src/poolhouse/authority.py", "src/poolhouse/keystore.py",
                                  "src/poolhouse/sentinel/detect.py", "scripts/hooks/pre-push", ".github/workflows/ci.yml"])
def test_a_branch_behind_development_that_touches_what_judges_or_guards_is_refused_even_with_no_shared_path(world, path):
    compare(world.tmp_path, DEV, world.head, files=[path], behind_by=1)
    compare(world.tmp_path, "b" * 40, DEV, files=["docs/z.md"])
    done = base.run(world, world.lead)
    assert done.returncode == 1 and path in done.stderr, done.stderr
    assert world.writes() == []


def test_a_comparison_gh_cannot_make_refuses_the_accept(world):
    (world.tmp_path / "replies" / next(p.name for p in (world.tmp_path / "replies").iterdir() if "compare" in p.name)).unlink()
    done = base.run(world, world.lead)
    assert done.returncode == 1 and "could not compare" in done.stderr
    assert world.writes() == []


def test_a_reject_is_not_held_up_by_a_branch_that_is_behind(world):
    compare(world.tmp_path, DEV, world.head, files=["src/poolhouse/authority.py"], behind_by=9)
    done = base.run(world, world.lead, "reject")
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("files,ok", [
    (["tests/test_a.py", "docs/b.md", ".github/workflows/ci.yml"], True),
    (["tests/../src/poolhouse/x.py"], False), (["/etc/passwd"], False), ([], False), (["docs/agent-policy.md"], False),
    (["docs/data.json"], False), (["Docs/b.md"], False), (["tests/fixtures/run.sh"], False), (["scripts/lead-review"], False)])
def test_the_delta_scope_is_what_it_lists_and_nothing_else(files, ok):
    assert (review_scope.delta_refusal(files) == "") is ok


def test_the_attack_paths_a_delta_could_hide_in_are_each_refused():
    """A delta reviewer reads little, so what could change behaviour is refused by name: workflow files other than ci.yml, hooks, the scripts
    that judge, contracts, app code and guard tests, each in a pull request that otherwise changes only documentation."""
    for path in (".github/workflows/release.yml", ".github/workflows/ci.yml.bak", "scripts/review_scope.py", "scripts/budgets",
                 "contracts/glossary-rules.toml", "budgets.json", "tests/test_budgets.py", "tests/test_redteam_isolation.py",
                 "tests/test_weakened_reading.py", "tests/sub/conftest.py", "pyproject.toml", "HANDOFF.md", "CLAUDE.md"):
        assert review_scope.delta_refusal(["docs/a.md", path]), path


def test_behind_by_nothing_is_never_refused_and_the_security_paths_are_the_listed_ones():
    assert review_scope.stale_refusal(0, ["src/poolhouse/authority.py"], ["src/poolhouse/authority.py"]) == ""
    assert not review_scope.stale_refusal(2, ["docs/a.md"], ["src/x.py"])
    assert review_scope.stale_refusal(2, ["docs/a.md"], ["docs/a.md"])


def test_a_behind_branch_whose_comparison_fills_the_most_github_lists_is_refused(world):
    """GitHub lists 300 files alphabetically, so 300 documents sorting first can hide `src/poolhouse/isolation/`: the cap holds on the branch's side too."""
    many = [f"docs/{i:03}.md" for i in range(review_scope.TOO_MANY)]
    compare(world.tmp_path, DEV, world.head, files=many, behind_by=5)
    compare(world.tmp_path, "b" * 40, DEV, files=["docs/z.md"])
    done = base.run(world, world.lead)
    assert done.returncode == 1 and "not known whole" in done.stderr, done.stderr
    assert world.writes() == []


@pytest.mark.parametrize("path", [
    "src/poolhouse/workspace/landing.py", "src/poolhouse/workspace/release_check.py", "src/poolhouse/devbranch.py",
    "src/poolhouse/node_signing.py", "src/poolhouse/node_key.py", "src/poolhouse/serverkeys.py", "src/poolhouse/decide/guards/x.py",
    "src/poolhouse/agent_job_guard.py", "src/poolhouse/harnesshook.py", "src/poolhouse/redteam/x.py", "contracts/x.json",
    "scripts/release-key", "scripts/github-protection-apply", "scripts/test", "scripts/dev-branch-rule", "AGENTS.md", "CLAUDE.md",
    "pyproject.toml", "src/poolhouse/anything_new.py", "tests/test_x_guard.py", "docs/agent-policy.md"])
def test_a_behind_branch_is_accepted_only_for_plain_tests_and_documentation(path):
    assert review_scope.stale_refusal(2, ["docs/a.md", path], ["docs/z.md"]), path
    assert not review_scope.stale_refusal(2, ["docs/a.md", "tests/test_plain.py"], ["docs/z.md"])


@pytest.mark.parametrize("path", [
    "tests/Conftest.py", "tests/test_GUARD_x.py", "docs/AGENTS.md", "docs/glossary.md", "tests/__init__.py", "tests/github_support.py",
    "tests/git_world.py", "tests/node_kit.py", "tests/test_github_protection.py", "tests/test_dev_branch_rule.py",
    "tests/test_hooks_rename_aware.py", "tests/test_ci_runs_the_gate.py", "tests/test_release_workflows.py"])
def test_a_delta_cannot_hide_in_a_kit_a_pin_or_a_name_that_only_differs_in_case(path):
    assert review_scope.delta_refusal(["docs/a.md", path]), path


def test_a_job_and_the_test_that_pins_it_do_not_move_in_one_delta():
    assert review_scope.delta_refusal([".github/workflows/ci.yml", "tests/test_ci_runs_the_gate.py"])
    assert review_scope.delta_refusal([".github/workflows/ci.yml", "tests/test_release_workflows.py"])
    assert not review_scope.delta_refusal([".github/workflows/ci.yml", "tests/test_plain.py", "docs/a.md"])


@pytest.mark.parametrize("helper", [
    "tests/memory_keys.py", "tests/web_site.py", "tests/foreign_writers.py", "tests/confinement.py", "tests/taint_session.py",
    "tests/extras.py", "tests/pool_check/test_x.py", "tests/pool_check/helper.py", "tests/test_sub/x.py", "tests/fixtures/data.py"])
def test_only_a_test_file_directly_in_tests_is_a_delta_or_accepted_behind(helper):
    """The helper modules `conftest.py` imports (autouse fixtures among them) change how every test runs."""
    assert review_scope.delta_refusal(["docs/a.md", helper]), helper
    assert review_scope.stale_refusal(2, ["docs/a.md", helper], ["docs/z.md"]), helper


@pytest.mark.parametrize("gate", ["tests/test_no_data_files.py", "tests/test_affected_scripts.py", "tests/test_onboard_human.py",
                                  "tests/test_cli_reference.py", "tests/test_documented_env_vars.py", "tests/test_net_no_bypass.py"])
def test_the_gates_structure_tests_are_never_a_delta(gate):
    assert review_scope.delta_refusal([gate])


def test_every_structure_test_of_the_gate_and_every_test_module_conftest_loads_is_denied():
    """Derived from the tree, so a new one fails here: the files `scripts/test` runs as the gate, and each `test_*` module `conftest.py` imports."""
    import ast
    import re

    names = set(re.findall(r'"(tests/test_[a-z_]+\.py)"', (ROOT / "scripts" / "test").read_text().split("def gate_steps")[1].split("STALE_HINTS")[0]))
    tree = ast.parse((ROOT / "tests" / "conftest.py").read_text())
    for node in ast.walk(tree):
        module = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        names |= {f"tests/{m.removeprefix('tests.')}.py" for m in module if m.removeprefix("tests.").startswith("test_")}
    assert len(names) >= 10
    assert [n for n in sorted(names) if not review_scope.delta_refusal([n])] == []
