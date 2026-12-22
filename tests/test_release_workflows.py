"""What the release workflows must keep doing, since nothing else runs them here.

release-please opens its pull request with the action's own token, and a workflow run on
such a pull request waits for approval that nobody gives -- every one since 2026-09-03 sat
`action_required`. So the release branch is tested by release-please.yml calling ci.yml,
not by the pull request triggering it.
"""

from __future__ import annotations

import ast
import base64
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def read(name: str) -> dict[str, Any]:
    """A workflow file as a mapping. ``on:`` parses as the boolean True in YAML 1.1."""
    loaded = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    loaded["on"] = loaded.pop(True, loaded.get("on"))
    return loaded


CI = read("ci.yml")
PLEASE = read("release-please.yml")
RELEASE_FILE = "release.yml"
RELEASE = read(RELEASE_FILE)
BUILD_FILE = "release-build.yml"
BUILD = read(BUILD_FILE)
DRY_RUN_FILE = "release-dry-run.yml"
DRY_RUN = read(DRY_RUN_FILE)


def checkouts() -> list[dict[str, Any]]:
    """The checkouts of the tree under test; the base commit's checker copy is separate."""
    return [step for job in CI["jobs"].values() for step in job["steps"]
            if str(step.get("uses", "")).startswith("actions/checkout@")
            and (step.get("with") or {}).get("path") != "trusted"]


def trusted_checkouts() -> list[dict[str, Any]]:
    return [step for job in CI["jobs"].values() for step in job["steps"]
            if (step.get("with") or {}).get("path") == "trusted"]


def test_the_checkers_of_a_pull_request_come_from_its_base():
    found = trusted_checkouts()
    assert len(found) == 2, "the gates and privacy jobs each check out the base"
    for step in found:
        assert step["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
        assert step["if"] == "github.event_name == 'pull_request'"


def test_the_gate_scripts_run_from_the_base_not_the_pull_request():
    runs = [str(s.get("run", "")) for s in CI["jobs"]["gates"]["steps"]]
    overlay = next(i for i, run in enumerate(runs) if "trusted/scripts/gates/*.py" in run)
    for needle in ("python scripts/budgets", "budgets-only-fall"):
        at = next(i for i, run in enumerate(runs) if needle in run)
        assert at > overlay, f"{needle} ran before the base commit's copy was in place"


def test_the_data_beside_the_checkers_is_the_pull_requests_own():
    """A pull request that moves a pin or a survivor row is measured against its own data."""
    overlay = next(s["run"] for s in CI["jobs"]["gates"]["steps"]
                   if "trusted/scripts/gates/*.py" in str(s.get("run", "")))
    assert "pinned.txt" not in overlay and "survivors.txt" not in overlay
    assert "rm -rf scripts/gates " not in overlay and "scripts/gates/*.py" in overlay


def test_the_name_hooks_run_from_the_base_not_the_pull_request():
    runs = [str(s.get("run", "")) for s in CI["jobs"]["privacy"]["steps"]]
    overlay = next(i for i, run in enumerate(runs) if "cp -R trusted/scripts/hooks" in run)
    for needle in ("no-real-names", "commit-msg"):
        at = next(i for i, run in enumerate(runs) if needle in run)
        assert at > overlay


def test_ci_names_no_caller_ref():
    """CodeQL's cache-poisoning rule: a job that runs under workflow_dispatch or schedule
    and checks out a ref an input names runs that ref in the default branch's cache scope.
    ci.yml is dispatched on a branch instead (`gh workflow run ci.yml --ref`)."""
    assert "workflow_call" not in CI["on"]
    assert "inputs.ref" not in yaml.safe_dump(CI)


def test_there_is_a_checkout_to_check():
    assert checkouts(), "ci.yml stopped checking anything out"


@pytest.mark.parametrize("step", checkouts(), ids=lambda s: s.get("uses", "?"))
def test_no_checkout_takes_its_ref_from_an_input(step):
    assert "inputs." not in str((step.get("with") or {}).get("ref", ""))


def test_development_pushes_have_their_own_concurrency_group():
    assert CI["concurrency"]["group"] == (
        "ci-${{ github.ref }}${{ github.event_name == 'push' && github.ref == 'refs/heads/0.3dev' && ':push' || '' }}")


@pytest.mark.parametrize("name", ["ci.yml", "release-dry-run.yml", "pool-check.yml"])
def test_only_superseded_pull_requests_and_ci_development_pushes_are_cancelled(name):
    concurrency = read(name)["concurrency"]
    expected = ("${{ github.event_name == 'pull_request' || "
                "(github.event_name == 'push' && github.ref == 'refs/heads/0.3dev') }}"
                if name == "ci.yml" else "${{ github.event_name == 'pull_request' }}")
    assert concurrency["cancel-in-progress"] == expected


def concurrency_expression(expression, event, ref):
    # Interpret only the literal, equality and short-circuit operations used by
    # the exact pinned expressions, without executing workflow text as Python.
    source = expression.replace("github.event_name", "event").replace("github.ref", "ref")

    def value(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return {"event": event, "ref": ref}[node.id]
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
            return value(node.left) == value(node.comparators[0])
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            result = value(node.values[0])
            for operand in node.values[1:]:
                if (isinstance(node.op, ast.And) and not result) or (isinstance(node.op, ast.Or) and result):
                    return result
                result = value(operand)
            return result
        raise AssertionError("unsupported concurrency expression")

    return value(ast.parse(source.replace("&&", " and ").replace("||", " or ").strip(), mode="eval").body)


def concurrency_group(event, ref):
    return re.sub(r"\$\{\{ (.*?) \}\}",
                  lambda match: str(concurrency_expression(match[1], event, ref)), CI["concurrency"]["group"])


@pytest.mark.parametrize(("incoming", "existing", "ref", "cancelled"), [
    ("push", "push", "refs/heads/0.3dev", True),
    ("push", "workflow_dispatch", "refs/heads/0.3dev", False),
    ("push", "schedule", "refs/heads/0.3dev", False),
    ("workflow_dispatch", "push", "refs/heads/0.3dev", False),
    ("pull_request", "pull_request", "refs/pull/42/merge", True),
    ("push", "push", "refs/heads/main", False),
    ("push", "push", "refs/heads/release-please--branches--main", False),
    ("push", "push", "refs/heads/otherdev", False),
    ("push", "push", "refs/tags/0.3dev", False),
    ("schedule", "schedule", "refs/heads/main", False),
])
def test_supersession_preserves_other_event_runs(incoming, existing, ref, cancelled):
    expression = CI["concurrency"]["cancel-in-progress"][3:-3]
    cancel = concurrency_expression(expression, incoming, ref)
    same_group = concurrency_group(incoming, ref) == concurrency_group(existing, ref)
    assert bool(cancel and same_group) is cancelled


def test_development_push_group_cannot_collide_with_a_literal_branch_suffix():
    # A colon cannot occur inside a Git ref; a hyphen could alias another branch.
    current = concurrency_group("push", "refs/heads/0.3dev")
    assert current != concurrency_group("workflow_dispatch", "refs/heads/0.3dev-push")
    assert current != concurrency_group("push", "refs/heads/0.3dev-push")


def test_a_shard_that_hangs_ends_within_thirty_minutes():
    """A shard holds the run's concurrency group, so a stuck one stops every newer run until it times out."""
    assert CI["jobs"]["shards"]["timeout-minutes"] <= 30


@pytest.mark.parametrize(("job", "limit"), [("windows", 30), ("gates", 10)])
def test_the_other_ci_jobs_keep_their_time_limits(job, limit):
    assert CI["jobs"][job]["timeout-minutes"] <= limit


REDTEAM_PATHS = ["src/poolhouse/**", "tests/redteam*/**", "tests/test_redteam_*.py", "docs/redteam/**", "scripts/redteam*"]


def test_the_redteam_runs_on_a_pull_request_that_touches_what_it_attacks_and_never_on_a_push():
    triggers = read("redteam.yml")["on"]
    assert "push" not in triggers
    assert set(REDTEAM_PATHS) <= set(triggers["pull_request"]["paths"])
    assert "schedule" in triggers and "workflow_dispatch" in triggers


def test_the_redteam_installs_the_extras_its_tests_import():
    """The red-team tests import the keystore and the web and store layers (collection fails without them)."""
    install = next(s["run"] for s in read("redteam.yml")["jobs"]["redteam"]["steps"] if "pip install" in str(s.get("run", "")))
    extras = install.split('".[')[1].split("]")[0].split(",")
    assert {"test", "redteam", "memory", "store", "hub", "web", "privacy", "guardrails", "mcp", "fleet-onboard"} <= set(extras)


def test_the_redteam_builds_the_node_its_tests_start():
    """The node fixture refuses a pytest run that names no built binary."""
    runs = [str(s.get("run", "")) for s in read("redteam.yml")["jobs"]["redteam"]["steps"]]
    built = next(i for i, run in enumerate(runs) if "scripts/testnode.py build" in run and "DEV_TEST_NODE_BINARY" in run)
    assert any("cargo" in run for run in runs[:built + 1]), "the build needs a Rust toolchain"
    assert built < next(i for i, run in enumerate(runs) if "python -m pytest" in run)


def test_a_redteam_run_cancels_only_a_superseded_pull_request_run():
    concurrency = read("redteam.yml")["concurrency"]
    assert concurrency["group"] == "redteam-${{ github.ref }}"
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_release_please_tests_the_branch_it_opened():
    job = PLEASE["jobs"]["release-pr"]
    assert job["if"] == "needs.propose.outputs.pr_branch != ''", "no pull request, no run"
    assert job["permissions"] == {"actions": "write", "contents": "write"}
    script = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert 'gh workflow run ci.yml --ref "$BRANCH"' in script
    assert 'gh workflow run release-dry-run.yml --ref "$BRANCH"' in script
    for step in job["steps"]:
        assert step["env"]["BRANCH"] == "${{ needs.propose.outputs.pr_branch }}"


FAKE_GH = '''#!/bin/sh
# `gh api` over the files in $FAKE_BRANCH; a PUT's arguments are recorded in $FAKE_BRANCH/put.
case "$*" in
  *"-X PUT"*) printf '%s\n' "$@" > "$FAKE_BRANCH/put" ;;
  *"--jq .sha"*) echo 0123abc ;;
  *release-please-manifest.json*) cat "$FAKE_BRANCH/.release-please-manifest.json" ;;
  *release-please-config.json*) cat "$FAKE_BRANCH/release-please-config.json" ;;
  *) exit 64 ;;
esac
'''


@pytest.mark.skipif(sys.platform == "win32", reason="the step is written for bash")
@pytest.mark.parametrize("version, forced, dropped", [
    ("0.3.0", "0.3.0", True),
    ("0.3.0-dev.1", "0.3.0", False),
    ("0.3.0", None, False),
])
def test_the_release_branch_drops_the_release_as_it_satisfies(tmp_path, version, forced, dropped):
    # Merging the release pull request is what removes the one-time `release-as`.
    steps = PLEASE["jobs"]["release-pr"]["steps"]
    drop = [i for i, step in enumerate(steps) if "release-as" in step.get("run", "")]
    dispatch = [i for i, step in enumerate(steps) if "gh workflow run" in step.get("run", "")]
    assert drop and drop[0] < dispatch[0], "the tests must run on the commit that drops it"

    package = {"package-name": "poolhouse"} | ({"release-as": forced} if forced else {})
    (tmp_path / "release-please-config.json").write_text(json.dumps({"packages": {".": package}}))
    (tmp_path / ".release-please-manifest.json").write_text(json.dumps({".": version}))
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    done = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", steps[drop[0]]["run"]], cwd=tmp_path,
        capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             "FAKE_BRANCH": str(tmp_path), "GH_REPO": "owner/repo", "BRANCH": "release-branch"})
    assert done.returncode == 0, done.stderr

    put = tmp_path / "put"
    assert put.exists() == dropped
    if dropped:
        fields = dict(line.split("=", 1) for line in put.read_text().splitlines() if "=" in line)
        assert fields["branch"] == "release-branch" and fields["sha"] == "0123abc"
        written = json.loads(base64.b64decode(fields["content"]))
        assert written == {"packages": {".": {"package-name": "poolhouse"}}}


def test_the_release_branch_is_read_from_the_action_and_not_guessed():
    steps = PLEASE["jobs"]["propose"]["steps"]
    named = [s for s in steps if s.get("id") == "pr"]
    assert named and "jq -r .headBranchName" in named[0]["run"]
    assert PLEASE["jobs"]["propose"]["outputs"]["pr_branch"] == "${{ steps.pr.outputs.branch }}"


def test_the_build_still_only_runs_for_a_release():
    assert PLEASE["jobs"]["build"]["if"] == "needs.propose.outputs.released == 'true'"


def test_the_test_extra_carries_what_these_tests_read():
    text = (WORKFLOWS.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert "pyyaml" in text, "this file parses YAML; the extra has to say so"


def upload_step() -> dict[str, Any]:
    steps = RELEASE["jobs"]["pypi"]["steps"]
    found = [s for s in steps
             if str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish@")]
    assert len(found) == 1, "one upload step, or the job is not what this file describes"
    return found[0]


def test_the_release_publishes_to_pypi():
    assert "pypi" in RELEASE["jobs"], "nothing uploads the wheels anywhere"


def test_the_workflow_filename_is_the_one_the_publisher_names():
    """PyPI matches a trusted publisher on owner, repository and workflow filename."""
    assert (WORKFLOWS / RELEASE_FILE).is_file()


def test_the_upload_mints_an_oidc_token():
    assert RELEASE["jobs"]["pypi"]["permissions"]["id-token"] == "write"


def id_token_jobs(workflow: dict[str, Any]) -> list[str]:
    """The jobs of ``workflow`` whose permissions name ``id-token``."""
    return [name for name, job in workflow["jobs"].items()
            if "id-token" in (job.get("permissions") or {})]


def test_only_the_upload_asks_for_the_oidc_token():
    assert id_token_jobs(RELEASE) == ["pypi"]
    assert "id-token" not in (RELEASE.get("permissions") or {})


def test_the_caller_grants_the_oidc_token_only_to_jobs_that_call_release():
    """A called workflow cannot ask for more than the calling job grants; without the grant
    release-please.yml fails at startup."""
    calls = [name for name, job in PLEASE["jobs"].items()
             if job.get("uses") == f"./.github/workflows/{RELEASE_FILE}"]
    assert calls == ["build"]
    assert id_token_jobs(PLEASE) == calls
    assert PLEASE["jobs"]["build"]["permissions"]["id-token"] == "write"
    assert "id-token" not in (PLEASE.get("permissions") or {})


def test_no_workflow_passes_every_secret_to_a_called_one():
    for name in ("release-please.yml", "release.yml", "release-dry-run.yml", "ci.yml"):
        assert "secrets: inherit" not in (WORKFLOWS / name).read_text(encoding="utf-8")
    assert "secrets" not in RELEASE["on"]["workflow_call"]


def test_the_signing_key_is_read_only_by_a_job_in_the_release_environment():
    jobs = {n: j for n, j in RELEASE["jobs"].items()
            if "secrets." in yaml.safe_dump(j)}
    assert sorted(jobs) == ["publish", "pypi"]
    assert all(job["environment"] == "release" for job in jobs.values())
    assert "secrets." not in yaml.safe_dump(BUILD)


def test_the_build_and_the_dry_run_hold_no_write_grant():
    called = {
        "release-dry-run.yml": list(DRY_RUN["jobs"].values()),
    }
    for name, jobs in called.items():
        for job in jobs:
            assert job["permissions"] == {"contents": "read"}, name
    assert BUILD["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in BUILD["jobs"].values())


def test_a_tag_publishes_only_a_commit_that_is_on_main():
    guard = RELEASE["jobs"]["guard"]
    run = next(s["run"] for s in guard["steps"] if "run" in s)
    assert "merge-base --is-ancestor" in run and "origin/main" in run
    assert "git fetch" not in run
    assert guard["steps"][0]["with"]["fetch-depth"] == 0
    for name in ("pypi", "publish"):
        assert "guard" in RELEASE["jobs"][name]["needs"]
        assert "needs.guard.result == 'success'" in RELEASE["jobs"][name]["if"]


def test_the_upload_passes_no_password():
    """A password is used instead of the OIDC token, so trusted publishing never runs."""
    with_ = upload_step().get("with") or {}
    assert "password" not in with_
    assert "user" not in with_
    assert not [k for k in with_ if "token" in k or "secret" in k]


def test_the_signing_key_reaches_the_upload_job_only_as_a_presence_check():
    steps = RELEASE["jobs"]["pypi"]["steps"]
    holders = [s for s in steps if "secrets." in yaml.safe_dump(s)]
    assert len(holders) == 1 and steps.index(holders[0]) == 0
    assert "test -n" in holders[0]["run"]
    assert "secrets." not in yaml.safe_dump(upload_step())


def test_the_upload_runs_in_the_release_environment():
    """The registered publisher names the `release` environment, whose deployment rules
    keep a branch's copy of this file from minting the token."""
    assert RELEASE["jobs"]["pypi"]["environment"] == "release"


def test_a_rerun_does_not_fail_on_a_version_already_there():
    assert (upload_step().get("with") or {})["skip-existing"] is True


def test_the_upload_waits_for_wheels_that_built():
    job = RELEASE["jobs"]["pypi"]
    assert "build" in job["needs"]
    assert "needs.build.outputs.wheels == 'success'" in job["if"], "always() uploads nothing"
    assert "always()" not in job["if"]


def test_the_github_release_says_pip_only_when_the_upload_succeeded():
    publish = RELEASE["jobs"]["publish"]
    assert "pypi" in publish["needs"]
    step = next(s for s in publish["steps"] if s.get("id") == "downloads")
    assert step["env"]["PYPI"] == "${{ needs.pypi.result }}"
    assert '[ "$PYPI" = "success" ]' in step["run"]


def test_a_failed_upload_still_releases_on_github():
    """A PyPI outage must not cost the bundles their release page."""
    assert "needs.pypi.result == 'success'" not in RELEASE["jobs"]["publish"]["if"]


def setups() -> list[dict[str, Any]]:
    return [step for job in CI["jobs"].values() for step in job["steps"]
            if str(step.get("uses", "")).startswith("actions/setup-python@")]


@pytest.mark.parametrize("step", setups(), ids=lambda s: str(s.get("with", {}).get(
    "python-version", "?")))
def test_no_job_that_checks_out_a_caller_ref_shares_a_package_cache(step):
    """CodeQL's cache-poisoning rule: ``ref: inputs.ref`` on a dispatch runs untrusted code in
    the default branch's context, and a cache it saved would be restored by trusted jobs."""
    with_ = step.get("with") or {}
    assert "cache" not in with_
    assert "cache-dependency-path" not in with_


def test_the_bundle_job_keeps_no_rust_cache():
    uses = [str(s.get("uses", "")) for s in BUILD["jobs"]["bundle"]["steps"]]
    assert not any(u.startswith("Swatinem/rust-cache@") for u in uses)


def bundle_runs() -> list[str]:
    """Each shell block of the bundle job, with its continuation lines joined."""
    return [str(s["run"]).replace("\\\n", " ") for s in BUILD["jobs"]["bundle"]["steps"]
            if "run" in s]


def test_the_bundle_is_set_up_and_opened_in_a_browser():
    assert any("packaging/smoke.py" in run for run in bundle_runs())


def windows_node_installs() -> list[tuple[str, str]]:
    """Each ``pip install`` line that comes before the Windows node tests, with its workflow."""
    found = []
    for name, workflow in (("ci.yml", CI), ("release-build.yml", BUILD)):
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                run = str(step.get("run", ""))
                if "tests/test_node_windows.py" not in run:
                    continue
                found += [(name, line) for line in run.splitlines() if "pip install" in line
                          and "pytest" in line]
    return found


def test_the_windows_node_tests_have_a_pip_install_to_check():
    assert {name for name, _ in windows_node_installs()} == {"ci.yml", "release-build.yml"}


@pytest.mark.parametrize("name,line", windows_node_installs())
def test_the_windows_node_tests_install_the_windows_api_package(name, line):
    """The node's Windows code imports win32api and win32security; PYTHONPATH=src installs no
    dependency of the package."""
    assert "pywin32" in line.split(), f"{name} runs the Windows node tests without pywin32"


def test_no_curl_is_piped_into_a_reader_that_stops_early():
    """`grep -q` closes the pipe on its first match; under pipefail curl then fails 23."""
    for run in bundle_runs():
        for line in run.splitlines():
            assert not ("curl" in line and "| grep -q" in line), line


def test_the_window_reopens_only_on_the_platform_that_has_the_event():
    """tauri defines `RunEvent::Reopen` on macOS alone."""
    main = (WORKFLOWS.parents[1] / "app" / "src-tauri" / "src" / "main.rs").read_text(
        encoding="utf-8").splitlines()
    at = [i for i, line in enumerate(main) if "RunEvent::Reopen" in line]
    assert at, "the window no longer handles a reopen"
    for i in at:
        assert main[i - 1].strip() == '#[cfg(target_os = "macos")]'


def release_checkouts() -> list[dict[str, Any]]:
    return [step for workflow in (RELEASE, BUILD) for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            if str(step.get("uses", "")).startswith("actions/checkout@")]


def test_release_can_be_called_by_another_workflow():
    assert "workflow_call" in RELEASE["on"], "release-please.yml cannot call an uncallable workflow"


def test_release_and_build_take_no_ref_input():
    for workflow in (RELEASE, BUILD):
        assert "ref" not in workflow["on"]["workflow_call"]["inputs"]
        assert "inputs.ref" not in yaml.safe_dump(workflow)


@pytest.mark.parametrize("step", release_checkouts(), ids=lambda s: s.get("uses", "?"))
def test_every_release_checkout_uses_the_callers_own_ref(step):
    assert "ref" not in (step.get("with") or {}) or "inputs." not in step["with"]["ref"]


def test_concurrent_release_runs_of_one_ref_cancel_each_other():
    assert RELEASE["concurrency"]["group"] == "release-${{ github.ref }}"
    assert RELEASE["concurrency"]["cancel-in-progress"] is True


def test_the_release_tag_is_optional_so_a_dry_build_can_omit_it():
    tag = RELEASE["on"]["workflow_call"]["inputs"]["tag"]
    assert tag["required"] is False
    assert tag["default"] == ""


def test_pypi_only_runs_once_the_project_is_registered():
    assert "vars.PYPI_ENABLED == 'true'" in RELEASE["jobs"]["pypi"]["if"]


def test_the_dry_run_can_be_dispatched_on_the_release_branch():
    """The release pull request is green only once every bundle builds and passes the smoke
    check; release-please.yml dispatches this on the branch, with no tag, so nothing publishes."""
    assert "workflow_dispatch" in DRY_RUN["on"]
    assert "tag" not in (DRY_RUN["jobs"]["build"].get("with") or {})


def test_the_dry_run_does_not_run_on_a_development_push():
    assert "push" not in DRY_RUN["on"] and "schedule" in DRY_RUN["on"]


def test_the_dry_run_path_filter_covers_what_ships_the_app():
    paths = DRY_RUN["on"]["pull_request"]["paths"]
    for expected in (
        "app/**",
        "packaging/**",
        "src/poolhouse/fleet/**",
        "src/poolhouse/ui/**",
        ".github/workflows/release*.yml",
    ):
        assert expected in paths


def test_no_workflow_but_ci_and_codeql_starts_on_a_push_and_those_only_for_main_or_cheaply():
    """A push to a development branch starts the cheap gates job and the code scan; every other workflow runs on a
    pull request, the schedule or a dispatch."""
    for name in ("redteam.yml", "pool-check.yml", "release-dry-run.yml"):
        assert "push" not in read(name)["on"], name
    assert read("codeql.yml")["on"]["push"]["branches"] == ["main"]


def test_the_dry_run_calls_release_without_publishing():
    jobs = [job for job in DRY_RUN["jobs"].values() if "uses" in job]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["uses"] == f"./.github/workflows/{BUILD_FILE}"
    assert "with" not in job or "tag" not in job["with"]


@pytest.mark.parametrize("job", ["upgrade-headless", "upgrade-app"])
def test_the_dry_run_upgrades_the_released_install_on_both_systems(job):
    found = DRY_RUN["jobs"][job]
    assert found["strategy"]["matrix"]["os"] == ["macos-15", "windows-latest"]
    runs = "\n".join(str(step.get("run", "")) for step in found["steps"])
    assert "packaging/upgrade_check.py " + job.removeprefix("upgrade-") in runs


def test_the_smoke_screenshots_are_not_published():
    publish = RELEASE["jobs"]["publish"]["steps"]
    runs = [step.get("run", "") for step in publish]
    cleared = next(i for i, run in enumerate(runs) if "-smoke" in run and "rm " in run)
    uploads = [i for i, step in enumerate(publish) if "gh release" in step.get("run", "")
               or "release" in str(step.get("uses", ""))]
    assert uploads and all(cleared < i for i in uploads)


def job_runs(job, event, ref, base=""):
    """Whether the `if` of a ci.yml job holds, read with only the operators and functions those conditions use."""
    condition = CI["jobs"][job].get("if")
    if condition is None:
        return True
    source = condition
    for name, plain in (("github.event_name", "event"), ("github.base_ref", "base"), ("github.ref", "ref")):
        source = source.replace(name, plain)
    source = source.replace("&&", " and ").replace("||", " or ")
    names = {"event": event, "ref": ref, "base": base}
    calls = {"always": lambda: True, "endsWith": lambda text, end: text.endswith(end)}

    def value(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return names[node.id]
        if isinstance(node, ast.Call):
            return calls[node.func.id](*[value(one) for one in node.args])
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.NotEq)):
            same = value(node.left) == value(node.comparators[0])
            return same if isinstance(node.ops[0], ast.Eq) else not same
        if isinstance(node, ast.BoolOp):
            found = (value(one) for one in node.values)
            return all(found) if isinstance(node.op, ast.And) else any(found)
        raise AssertionError(f"unsupported job condition: {condition}")

    return bool(value(ast.parse(source.strip(), mode="eval").body))


DEV_PULL = ("pull_request", "refs/pull/42/merge", "0.3dev")
NIGHTLY = ("schedule", "refs/heads/main", "")   # a schedule runs on the default branch
FULL_RUNS = [("pull_request", "refs/pull/42/merge", "main"),
             ("workflow_dispatch", "refs/heads/0.3dev", ""), ("push", "refs/heads/main", "")]


@pytest.mark.parametrize("job", ["shards", "test"])
def test_the_full_suite_runs_for_main_and_a_dispatch_and_never_nightly_or_for_development(job):
    """It is slow and may be red: a pull request into a development branch and a push of one never wait for it. A skipped job
    still reports its check, so the check the repository requires is answered."""
    assert all(job_runs(job, *run) for run in FULL_RUNS)
    assert not job_runs(job, *DEV_PULL)
    assert not job_runs(job, "push", "refs/heads/0.3dev")
    assert not job_runs(job, *NIGHTLY)


@pytest.mark.parametrize("job", ["gates", "privacy", "licenses"])
def test_the_quick_required_checks_run_on_every_pull_request(job):
    assert all(job_runs(job, *run) for run in [DEV_PULL, *FULL_RUNS, ("push", "refs/heads/0.3dev", "")])


def test_the_affected_tests_run_on_a_development_pull_request_only():
    assert job_runs("affected", *DEV_PULL)
    assert not any(job_runs("affected", *run) for run in [*FULL_RUNS, ("push", "refs/heads/0.3dev", "")])


def test_the_affected_tests_run_the_selection_of_the_pull_requests_changes_on_macos():
    job = CI["jobs"]["affected"]
    assert job["runs-on"].startswith("macos-") and job["timeout-minutes"] <= 45
    checkout = next(s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0, "a failure is run again on the base commit"
    run = next(s["run"] for s in job["steps"] if "affected_push.py" in str(s.get("run", "")))
    assert 'affected_push.py "$GITHUB_BASE_REF"' in run and "HEAD^1" in run


def test_the_affected_tests_run_on_the_runners_the_plan_asks_for():
    planner, job = CI["jobs"]["affected-plan"], CI["jobs"]["affected"]
    assert job["needs"] == "affected-plan" and job["if"] == planner["if"]
    asks = next(s for s in planner["steps"] if "--plan" in str(s.get("run", "")))
    assert asks["run"].strip().endswith('--plan >> "$GITHUB_OUTPUT"')
    assert planner["outputs"] == {name: "${{ steps." + asks["id"] + ".outputs." + name + " }}" for name in ("count", "shards")}
    assert job["strategy"]["matrix"] == {"shard": "${{ fromJSON(needs.affected-plan.outputs.shards) }}"}
    assert job["strategy"]["fail-fast"] is False
    run = next(s["run"] for s in job["steps"] if "affected_push.py" in str(s.get("run", "")))
    assert '--shard "${{ matrix.shard }}/${{ needs.affected-plan.outputs.count }}"' in run


@pytest.mark.parametrize("name", ["redteam.yml", "pool-check.yml", "release-dry-run.yml"])
def test_a_long_workflow_waits_for_a_pull_request_into_main(name):
    assert read(name)["on"]["pull_request"]["branches"] == ["main"]


def test_ci_installs_browser_dependencies_before_the_slow_suites():
    project = tomllib.loads((WORKFLOWS.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert any("scrape" in dependency for dependency in project["project"]["optional-dependencies"]["test"])
    for name in ("shards", "macos"):
        steps = CI["jobs"][name]["steps"]
        browser = next(i for i, step in enumerate(steps) if "playwright install" in str(step.get("run", "")))
        tests = next(i for i, step in enumerate(steps) if step.get("name") == "tests")
        assert browser < tests
        assert "chromium" in steps[browser]["run"]


def test_nothing_is_published_unless_the_whole_suite_passed_on_the_commit():
    release = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml").read_text())
    jobs = release["jobs"]
    gate = next(step["run"] for step in jobs["guard"]["steps"] if step.get("name") == "the whole test suite passed on this commit")
    assert "--workflow ci.yml" in gate and "--branch main --event push" in gate and "exit 1" in gate
    for name in ("pypi", "publish"):
        assert "guard" in jobs[name]["needs"] and "needs.guard.result == 'success'" in jobs[name]["if"]
    for name in ("shards", "test", "macos", "agent-job-suite", "gates", "gate-node", "windows"):
        assert job_runs(name, "push", "refs/heads/main"), f"{name} does not run for the push the release waits for"


def test_a_release_stays_a_draft_until_the_guard_let_it_be_published():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "release-please-config.json").read_text())
    assert config["draft"] is True and config["force-tag-creation"] is True
    publish = yaml.safe_load((root / ".github" / "workflows" / "release.yml").read_text())["jobs"]["publish"]
    upload = next(step for step in publish["steps"] if "action-gh-release" in str(step.get("uses", "")))
    assert upload["with"]["draft"] is False and "guard" in publish["needs"]

