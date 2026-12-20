"""A `gh` on PATH that answers GET requests from canned JSON and records every call."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = "ownerlogin/poolhouse-test"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "github-protection"
GIT_ISOLATION = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def codes(out):
    """The finding codes in the output of the script."""
    return {line.split()[0] for line in out.splitlines() if "->" in line}


def ruleset(name, target, include, rules, bypass=()):
    return {"name": name, "target": target, "enforcement": "active", "bypass_actors": list(bypass),
            "conditions": {"ref_name": {"include": include, "exclude": []}}, "rules": rules}


GOOD = {
    f"repos/{REPO}/rulesets": [{"id": 1, "name": "main"}, {"id": 2, "name": "development"},
                                  {"id": 3, "name": "release-tags"}],
    f"repos/{REPO}/rulesets/1": ruleset("main", "branch", ["~DEFAULT_BRANCH"], [
        {"type": "deletion"}, {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {
            "required_approving_review_count": 0, "require_code_owner_review": False,
            "dismiss_stale_reviews_on_push": False, "require_last_push_approval": False}},
        {"type": "required_status_checks", "parameters": {"required_status_checks": [
            {"context": "gates"}, {"context": "privacy"}, {"context": "licenses"},
            {"context": "test (ubuntu-latest, 3.13, --slow)"}]}}]),
    f"repos/{REPO}/rulesets/2": ruleset("development", "branch", ["refs/heads/*dev"], [
        {"type": "deletion"}, {"type": "non_fast_forward"}]),
    f"repos/{REPO}/rulesets/3": ruleset("release-tags", "tag", ["refs/tags/v*"], [
        {"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"},
        {"type": "creation"}]),
    f"repos/{REPO}/environments/release": {
        "can_admins_bypass": False,
        "protection_rules": [{"type": "required_reviewers", "reviewers": [
            {"type": "User", "reviewer": {"login": "ownerlogin"}}]}],
        "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}},
    f"repos/{REPO}/environments/release/deployment-branch-policies": {"branch_policies": [
        {"name": "main", "type": "branch"}]},
    f"repos/{REPO}/actions/secrets": {"secrets": []},
    f"repos/{REPO}/environments/release/secrets": {"secrets": [{"name": "RELEASE_SIGNING_KEY"}]},
    f"repos/{REPO}/actions/permissions/workflow": {
        "default_workflow_permissions": "read", "can_approve_pull_request_reviews": False},
    f"repos/{REPO}/actions/permissions": {"allowed_actions": "selected", "sha_pinning_required": True},
    f"repos/{REPO}/actions/permissions/fork-pr-contributor-approval": {
        "approval_policy": "all_external_contributors"},
    f"repos/{REPO}": {
        "allow_auto_merge": False, "permissions": {"admin": False, "push": True},
        "security_and_analysis": {k: {"status": "enabled"} for k in (
            "secret_scanning", "secret_scanning_push_protection", "dependabot_security_updates")}},
    "user": {"login": "agent-app", "id": 7},
}

GH = """#!/bin/sh
if [ "$2" = -X ]; then
    method=$3; path=$4; body=$(cat)
    printf '%s %s %s\\n' "$method" "$path" "$body" >> "$GH_LOG"
    case " $GH_FAIL " in *" $path "*) echo "gh: HTTP 422" >&2; exit 1;; esac
    echo '{}'; exit 0
fi
if [ -n "$GH_NOAUTH" ]; then
    [ "$1" = repo ] || printf 'GET %s\\n' "$2" >> "$GH_LOG"
    echo "gh: To get started with GitHub CLI, please run:  gh auth login" >&2; exit 4
fi
if [ "$1" = repo ]; then echo "$GH_REPO"; exit 0; fi
if [ "$1" = pr ]; then
    if [ "$2" = view ]; then
        printf 'GET pr/%s\\n' "$3" >> "$GH_LOG"
        [ -f "$GH_REPLIES/pr_$3.json" ] && { cat "$GH_REPLIES/pr_$3.json"; exit 0; }
    elif [ "$2" = create ]; then
        printf 'CREATE pr %s\\n' "$(printf '%s ' "$@" | tr '\\n' ' ')" >> "$GH_LOG"
        echo "https://github.com/$GH_REPO/pull/7"; exit 0
    else
        printf 'COMMENT pr/%s %s\\n' "$3" "$(tr '\\n' ' ')" >> "$GH_LOG"
        case " $GH_FAIL " in *" pr/$3 "*) echo "gh: HTTP 422" >&2; exit 1;; esac
        exit 0
    fi
    echo "gh: Not Found (HTTP 404)" >&2; exit 1
fi
printf 'GET %s\\n' "$2" >> "$GH_LOG"
name=$(printf '%s' "$2" | tr '/' '_')
if [ -f "$GH_REPLIES/$name.json" ]; then
    if [ "$3" = --include ]; then
        printf 'HTTP/2.0 200 OK\\n'; cat "$GH_REPLIES/$name.headers" 2>/dev/null; printf '\\n'
    fi
    cat "$GH_REPLIES/$name.json"; exit 0
fi
echo "gh: Not Found (HTTP 404)" >&2
exit 1
"""


def serve(tmp_path, monkeypatch, replies, fail="", headers=None):
    """Put a `gh` on PATH that answers each GET from ``replies`` and logs its arguments.

    ``headers`` maps a path to the response headers printed under `--include`.
    """
    bin_dir, store = tmp_path / "bin", tmp_path / "replies"
    bin_dir.mkdir()
    store.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    for path, body in replies.items():
        (store / f"{path.replace('/', '_')}.json").write_text(json.dumps(body))
    for path, fields in (headers or {}).items():
        (store / f"{path.replace('/', '_')}.headers").write_text(
            "".join(f"{name}: {value}\n" for name, value in fields.items()))
    log = tmp_path / "gh.log"
    log.write_text("")
    monkeypatch.setenv("GH_LOG", str(log))
    monkeypatch.setenv("GH_REPLIES", str(store))
    monkeypatch.setenv("GH_REPO", REPO)
    monkeypatch.setenv("GH_FAIL", fail)
    monkeypatch.setenv("GH_NOAUTH", "")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def pull(tmp_path, number, head, base, **found):
    """After `serve`: what `gh pr view NUMBER` answers (canned). ``found`` may hold ``review``, the state of the `lead-review`
    commit status on ``head``; ``check_run``, the conclusion of a workflow job of the same name, which is not that status;
    ``author_agent``, ``state``, ``bot`` and ``commit_bodies``, the message bodies of its commits."""
    review, check_run, author_agent = (found.get(key, "") for key in ("review", "check_run", "author_agent"))
    rollup = [{"__typename": "CheckRun", "name": "gates", "conclusion": "SUCCESS"}]
    if review:
        rollup.append({"__typename": "StatusContext", "context": "lead-review", "state": review})
    if check_run:
        rollup.append({"__typename": "CheckRun", "name": "lead-review", "conclusion": check_run})
    body = "A change.\n" + (f"\nAuthor-agent: {author_agent}\n" if author_agent else "")
    reply = {"number": number, "state": found.get("state", "OPEN"), "baseRefName": base, "headRefName": "work/change",
             "headRefOid": head, "body": body, "author": {"login": "someone", "is_bot": found.get("bot", False)},
             "statusCheckRollup": rollup, "commits": [{"messageBody": b} for b in found.get("commit_bodies", ())]}
    (tmp_path / "replies" / f"pr_{number}.json").write_text(json.dumps(reply))


def compare(tmp_path, base, head, files=(), commits=(), **found):
    """After `serve`: what `gh api repos/{owner}/{repo}/compare/BASE...HEAD` answers (canned): the ``files`` (a name, or a tuple of name
    and previous name), the ``commits`` (oldest first); ``found`` may hold ``status`` (ahead), ``behind_by`` (0) and ``merge_base``."""
    listed = [{"filename": f} if isinstance(f, str) else {"filename": f[0], "previous_filename": f[1]} for f in files]
    reply = {"status": found.get("status", "ahead"), "behind_by": found.get("behind_by", 0),
             "merge_base_commit": {"sha": found.get("merge_base", "b" * 40)}, "files": listed, "commits": [{"sha": c} for c in commits]}
    name = f"repos/{{owner}}/{{repo}}/compare/{base}...{head}".replace("/", "_")
    (tmp_path / "replies" / f"{name}.json").write_text(json.dumps([reply]))


def sign_out(monkeypatch):
    """Make every call of the `gh` from ``serve`` exit 4, as `gh` does when it holds no credential."""
    monkeypatch.setenv("GH_NOAUTH", "1")


@pytest.fixture(scope="module")
def gp():
    """The script, loaded once per test module."""
    loader = importlib.machinery.SourceFileLoader("github_protection", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("github_protection", loader))
    loader.exec_module(module)
    return module


def git_checkout(root, origin, *config):
    """A checkout at ``root`` on branch trunk with ``origin``, then each of ``config`` run as a git command."""
    root.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **GIT_ISOLATION}
    for args in (("init", "-q", "-b", "trunk"), ("remote", "add", "origin", origin), *config):
        subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)
    return root


@pytest.fixture(scope="module")
def clean_checkout(tmp_path_factory):
    """A checkout whose only configuration is an https origin with no login."""
    return git_checkout(tmp_path_factory.mktemp("clean-checkout"), f"https://github.com/{REPO}.git")


@pytest.fixture
def device(gp, clean_checkout, tmp_path_factory, monkeypatch):
    """The device a test runs on: no git configuration but the clean checkout's, an empty home, no askpass."""
    for name, value in GIT_ISOLATION.items():
        monkeypatch.setenv(name, value)
    for name in ("GIT_ASKPASS", "SSH_ASKPASS"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(gp, "CHECKOUT", clean_checkout)
    return home
