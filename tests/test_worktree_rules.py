"""The hooks that protect checkout and branch changes, run as scripts with JSON on stdin."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from git_template import copy_checkout

from poolhouse import coding_policy, harnesshook, harnesspolicy, worktreerules

HOOKS = Path(__file__).resolve().parent.parent / "scripts" / "hooks"
BASH, EDIT = HOOKS / "claude-bash-guard", HOOKS / "claude-edit-guard"
START, COMMIT = HOOKS / "claude-subagent-start", HOOKS / "primary-only"
BLOCKED, ALLOWED = 2, 0
CLEAN = {k: v for k, v in os.environ.items()
         if k not in ("POOLHOUSE_GUARD", "CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE")}


def git(where: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    *args], check=True, capture_output=True)


def _checkout(root):
    primary = root / "primary"
    (primary / "scripts" / "hooks").mkdir(parents=True)
    (primary / "scripts" / "hooks" / "primary-only").write_text("", encoding="utf-8")
    (primary / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "dev", str(primary)], check=True)
    git(primary, "add", "-A")
    git(primary, "commit", "-qm", "chore: start")
    git(primary, "worktree", "add", "-q", "-b", "work", str(root / "work"))
    git(primary, "worktree", "add", "-q", "-b", "nested", str(primary / ".claude" / "worktrees" / "inside"))


@pytest.fixture
def repo(tmp_path):
    """A primary checkout on `dev` holding the opt-in marker, and a linked worktree on `work`."""
    copy_checkout("worktree-rules", _checkout, tmp_path, "primary", "work")
    primary = (tmp_path / "primary").resolve()
    return primary, (tmp_path / "work").resolve(), (primary / ".claude" / "worktrees" / "inside").resolve()


def hook(script: Path, event: dict, **env: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, str(script)], input=json.dumps(event), text=True, capture_output=True,
                          env={**CLEAN, **env})
    assert done.returncode in (BLOCKED, ALLOWED), done.stderr
    return done.returncode, done.stderr if done.returncode == BLOCKED else done.stdout


def bash(command: str, cwd: Path, **env: str) -> int:
    code, said = hook(BASH, {"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": command}}, **env)
    if code == BLOCKED:
        assert "git worktree add" in said or "pip install -e" in said or "--ff-only" in said, said
    return code


def edit(path: Path, cwd: Path, tool: str = "Write", key: str = "file_path", **env: str) -> int:
    code, said = hook(EDIT, {"tool_name": tool, "cwd": str(cwd),
                             "tool_input": {key: str(path), "content": "y = 2\n"}}, **env)
    if code == BLOCKED:
        assert "git worktree add -b" in said, said
    return code


@pytest.mark.parametrize("tool, key", [("Write", "file_path"), ("Edit", "file_path"),
                                       ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")])
def test_a_write_into_the_primary_development_checkout_is_allowed(repo, tool, key):
    primary, work, _ = repo
    assert edit(primary / "a.py", work, tool, key) == ALLOWED
    assert edit(primary / "new" / "deep" / "b.py", primary, tool, key) == ALLOWED


def test_a_write_in_any_other_tree_or_outside_the_repository_is_allowed(repo, tmp_path):
    primary, work, inside = repo
    assert edit(work / "a.py", work) == ALLOWED
    assert edit(inside / "a.py", primary) == ALLOWED
    assert edit(tmp_path / "scratch.txt", primary) == ALLOWED
    assert edit(Path.home() / ".claude" / "x.md", primary) == ALLOWED


def test_the_edit_guard_can_be_switched_off(repo):
    primary, work, _ = repo
    assert edit(primary / "a.py", work, POOLHOUSE_GUARD="off") == ALLOWED


@pytest.mark.parametrize("command", [
    "git checkout work", "git switch -c fresh", "git switch main", "git switch --detach work",
    "git switch -f work", "git switch work -- a.py", "git reset --hard",
    "git restore a.py", "git stash", "git rebase work", "git cherry-pick abc", "git am p.patch",
    "git apply p.patch", "git merge work", "git merge --no-ff work", "git merge --ff-only a b",
    "git merge --ff-only origin/work:x", "cd . && git stash",
])
def test_a_tree_changing_git_command_in_the_primary_checkout_is_refused(repo, command):
    primary, _, _ = repo
    assert bash(command, primary) == BLOCKED


@pytest.mark.parametrize("command", [
    "git add a.py", "git commit -m x", "FOO=1 git commit -m x", "echo hi && git add a.py",
    "git -c core.editor=true commit", "(git commit -m x)",
    "git merge --ff-only work", "git merge --ff-only work && git push origin dev", "git merge origin/dev",
    "git worktree remove ../work", "git worktree add -b x ../x dev", "git worktree prune",
    "git worktree list", "git branch -d work", "git fetch origin", "git status", "git log --oneline",
    "git diff HEAD", "echo 'git commit'", "grep -rn 'git add' docs/", "git branch --show-current",
    "git apply --check p.patch", "git apply --stat p.patch",
])
def test_landing_and_reading_are_allowed_in_the_primary_checkout(repo, command):
    primary, _, _ = repo
    assert bash(command, primary) == ALLOWED


@pytest.mark.parametrize("command", [
    "git add a.py", "git commit -m x", "git reset --hard dev", "git rebase dev",
    "git checkout -b more", "git merge dev",
])
def test_an_agent_in_its_own_worktree_may_do_all_of_it(repo, command):
    _, work, inside = repo
    assert bash(command, work) == ALLOWED
    assert bash(command, inside) == ALLOWED


LANDING_WITH_REDIRECTS = [
    "git merge --ff-only work 2>&1 | tail -1", "git merge --ff-only work >/dev/null 2>&1",
    "git merge --ff-only work &> out", "git merge --ff-only work &>out", "git merge --ff-only work 2>out",
    "git merge --ff-only work 2> out", "git merge --ff-only work > out 2>&1", "git merge --ff-only work >> out",
    "git merge --ff-only work 2>/dev/null; git status", "git merge --ff-only work < /dev/null",
    "git merge --ff-only work <<EOF\nbody\nEOF", "git worktree remove ../work 2>&1",
    "git worktree remove ../work >/dev/null 2>&1", "git branch -d work 2>&1", "git branch -d work 2>/dev/null",
]


@pytest.mark.parametrize("command", LANDING_WITH_REDIRECTS)
def test_a_redirection_is_not_an_argument_of_the_command_it_follows(repo, command):
    primary, _, _ = repo
    assert bash(command, primary) == ALLOWED


def test_a_landing_merge_after_cd_to_the_primary_checkout_may_carry_redirections(repo):
    primary, work, _ = repo
    assert bash(f"cd {primary} && git merge --ff-only work 2>&1 | tail -1; git status", work) == ALLOWED
    assert bash(f"cd {primary} && git merge --ff-only work 2>&1 | tail -1; git commit -m x", work) == ALLOWED


@pytest.mark.parametrize("command", [
    "git merge --no-ff work 2>&1",
    "git merge --ff-only a b 2>&1", "git merge work &> out",
])
def test_a_redirection_does_not_hide_a_refused_command(repo, command):
    primary, _, _ = repo
    assert bash(command, primary) == BLOCKED


def test_a_redirection_after_a_cd_or_an_install_is_still_read(repo):
    primary, work, _ = repo
    assert bash(f"cd {work} 2>&1 && git commit -m x", primary) == ALLOWED
    assert bash(f"git -C {primary} add a.py 2>&1", work) == ALLOWED
    assert bash("pip install -e . 2>&1 | tail -1", work) == ALLOWED
    assert bash("pip install -e . >log", work) == ALLOWED
    assert bash("pip install requests 2>&1", work) == ALLOWED


def test_the_directory_a_compound_command_runs_in_is_followed(repo):
    primary, work, _ = repo
    assert bash(f"cd {work} && git commit -m x", primary) == ALLOWED
    assert bash(f"git -C {work} commit -m x", primary) == ALLOWED
    assert bash(f"cd {primary} && git commit -m x", work) == ALLOWED
    assert bash(f"git -C {primary} add a.py", work) == ALLOWED


def test_the_bash_guard_can_be_switched_off(repo):
    primary, _, _ = repo
    assert bash("git commit -m x", primary, POOLHOUSE_GUARD="off") == ALLOWED


@pytest.mark.parametrize("command", [
    "pip install -e .", "pip3 install -e '.[test]'", "uv pip install -e .", "pip install --editable .",
    "python3 -m pip install --editable=.", "FOO=1 pip install -e .",
])
def test_an_editable_install_is_allowed_from_any_checkout(repo, command):
    primary, work, inside = repo
    for where in (primary, work, inside):
        assert bash(command, where) == ALLOWED


def test_the_primary_checkout_may_switch_to_an_existing_branch(repo):
    primary, _, _ = repo
    assert bash("git switch work", primary) == ALLOWED
    assert bash("git switch 0.3dev", primary) == ALLOWED
    assert bash("cd . && git switch work && git status", primary) == ALLOWED


@pytest.mark.parametrize("command", ["pip install requests", "pip install -r r.txt"])
def test_noneditable_installs_are_allowed(repo, command):
    primary, work, _ = repo
    assert bash(command, primary) == ALLOWED
    assert bash(command, work) == ALLOWED


def test_a_repository_without_the_marker_is_left_alone(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    (other / "f.py").write_text("", encoding="utf-8")
    assert edit(other / "f.py", other) == ALLOWED
    assert bash("git commit -m x", other) == ALLOWED


def test_a_subagent_is_told_the_rule_and_the_development_branch(repo):
    primary, work, _ = repo
    code, said = hook(START, {"hook_event_name": "SubagentStart", "cwd": str(work)})
    context = json.loads(said)["hookSpecificOutput"]
    assert code == ALLOWED and context["hookEventName"] == "SubagentStart"
    assert "development branch dev" in context["additionalContext"]
    assert str(primary) in context["additionalContext"]


def commit(cwd: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(COMMIT)], cwd=cwd, text=True, capture_output=True, env={**CLEAN, **env})


def test_an_agent_can_commit_in_the_primary_development_checkout(repo):
    primary, work, _ = repo
    refused = commit(primary, CLAUDECODE="1")
    assert refused.returncode == 0
    assert commit(primary).returncode == 0
    assert commit(work, CLAUDECODE="1").returncode == 0
    assert commit(primary, CLAUDECODE="1", POOLHOUSE_GUARD="off").returncode == 0


def test_an_agent_cannot_commit_on_the_development_branch_in_another_tree(repo):
    _, work, _ = repo
    assert commit(work, CLAUDECODE="1").returncode == 0
    git(work, "checkout", "-q", "--ignore-other-worktrees", "dev")
    refused = commit(work, CLAUDECODE="1")
    assert refused.returncode == 1 and "the development branch" in refused.stderr


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="requires a POSIX pseudoterminal")
def test_a_person_at_a_terminal_commits_anywhere(repo):
    primary, _, _ = repo
    master, slave = os.openpty()
    try:
        done = subprocess.run([sys.executable, str(COMMIT)], cwd=primary, stdin=slave, stdout=slave,
                              stderr=subprocess.PIPE, env=CLEAN)
    finally:
        os.close(master)
        os.close(slave)
    assert done.returncode == 0


def test_person_terminal_policy_permits_primary_and_worktree(repo, monkeypatch):
    primary, work, _ = repo
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert worktreerules.commit_refusal(primary, {}) == ""
    assert worktreerules.commit_refusal(work, {}) == ""


def test_the_harness_policy_applies_the_same_rule_to_codex_and_local_sessions(repo):
    primary, work, _ = repo
    patch = f"*** Begin Patch\n*** Update File: {primary / 'a.py'}\n*** End Patch"
    for name, args in [("Write", {"file_path": str(primary / "a.py")}),
                       ("apply_patch", {"input": patch}),
                       ("shell", {"command": ["git", "commit", "-m", "x"]}),
                       ("Bash", {"command": "git add a.py"})]:
        verdict = harnesspolicy.primary_decision(name, args, str(primary))
        assert verdict is None, name
    for name, args in [("Write", {"file_path": str(work / "a.py")}),
                       ("Bash", {"command": "git add a.py"})]:
        assert harnesspolicy.primary_decision(name, args, str(work)) is None


def test_the_harness_hook_uses_tool_policy_for_primary_development_writes(repo, monkeypatch):
    """A write into the primary checkout on its development branch is decided at once by the tool policy of the profile (an
    overwrite is destructive: denied with the reason under `guarded`, allowed under `yolo`; a new file is reversible), never by a
    lookup of who owns the path and never by asking anyone."""
    primary, work, _ = repo

    def decision(name: str, profile: str) -> dict:
        event = {"tool_name": "Write", "cwd": str(work), "tool_input": {"file_path": str(primary / name), "content": "value = 2\n" * 40}}
        return harnesshook.pre(event, harnesshook.Rail(coding_policy.Policy(profile), "t", roots=[str(primary)]))["hookSpecificOutput"]

    overwritten = decision("a.py", "guarded")
    assert overwritten["permissionDecision"] == "deny" and "the guarded profile runs no destructive call" in overwritten["permissionDecisionReason"]
    assert decision("a.py", "yolo")["permissionDecision"] == "allow"
    created = decision("brand-new.py", "guarded")
    assert created["permissionDecision"] == "allow", created


@pytest.mark.parametrize("name", ["a; touch pwned", "$(touch pwned)", "`touch pwned`", "-C", "a b\nc"])
def test_a_hostile_path_is_one_argv_item_and_never_reaches_a_shell(repo, tmp_path, name):
    primary, _, _ = repo
    here = tmp_path / "cwd"
    here.mkdir()
    worktreerules.checkouts(here / name)
    worktreerules.commit_refusal(str(here / name), {"CLAUDECODE": "1"})
    assert worktreerules.bash_refusal(f"cd '{here / name}' && git add a.py", str(here)) == ""
    assert worktreerules.edit_refusal([str(primary / name / "f.py")], str(here)) == ""
    assert not (here / "pwned").exists() and not Path("pwned").exists()


@pytest.mark.parametrize("variable", ["GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"])
def test_hook_repository_environment_does_not_change_checkout_identity(repo, monkeypatch, variable):
    primary, work, _ = repo
    selected = subprocess.run(["git", "-C", str(work), "rev-parse", "--absolute-git-dir"],
                              check=True, capture_output=True, text=True).stdout.strip()
    value = {"GIT_DIR": selected, "GIT_WORK_TREE": str(work),
             "GIT_COMMON_DIR": str(primary / ".git"), "GIT_INDEX_FILE": str(work / "other-index")}[variable]
    monkeypatch.setenv(variable, value)
    assert worktreerules.checkouts(primary) == (primary, primary)
    assert worktreerules.checkouts(work) == (work, primary)
    assert worktreerules.commit_refusal(work, {"POOLHOUSE_AGENT": "test"}) == ""
    assert worktreerules.commit_refusal(primary, {"POOLHOUSE_AGENT": "test"}) == ""


def test_read_only_stash_commands_are_allowed_in_the_primary_checkout(repo):
    primary, _, _ = repo
    assert worktreerules.bash_refusal("git stash list", str(primary)) == ""
    assert worktreerules.bash_refusal("git stash show -p", str(primary)) == ""
    assert worktreerules.bash_refusal("git stash", str(primary))
    assert worktreerules.bash_refusal("git stash pop", str(primary))


def test_main_branch_edits_and_commits_are_refused(repo):
    primary, work, _ = repo
    git(primary, "checkout", "-q", "-b", "main")
    assert worktreerules.edit_refusal([str(primary / "a.py")], str(primary))
    assert worktreerules.bash_refusal("git add a.py", str(primary))
    assert worktreerules.bash_refusal("git commit -m x", str(primary))
    assert commit(primary, CLAUDECODE="1").returncode == 1
    assert edit(work / "a.py", work) == ALLOWED


def test_primary_development_write_does_not_reserve_workspace_ownership(repo, monkeypatch):
    primary, _, _ = repo
    monkeypatch.setattr(harnesshook, "decide",
                        lambda *args, **kwargs: harnesspolicy.Decision("allow", "reversible", "owned write"))
    event = {"tool_name": "Write", "cwd": str(primary),
             "tool_input": {"file_path": str(primary / "a.py")}}
    out = harnesshook.pre(event, harnesshook.Rail("plan-and-go", "worker", roots=[str(primary)]))
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"


def test_linked_main_checkout_edits_and_staging_are_refused(repo):
    primary, work, _ = repo
    git(work, "checkout", "-q", "-b", "main")
    assert worktreerules.edit_refusal([str(work / "a.py")], str(primary))
    assert worktreerules.bash_refusal(f"git -C {work} add a.py", str(primary))
    assert worktreerules.bash_refusal("git commit -m x", str(work))
    assert commit(work, CLAUDECODE="1").returncode == 1


def _published(repo):
    """The primary with `a.py` already published as `x = 2` at origin/dev, and its working copy holding exactly that."""
    primary, work, _ = repo
    (work / "a.py").write_text("x = 2\n", encoding="utf-8")
    git(work, "commit", "-qam", "chore: published")
    git(primary, "update-ref", "refs/remotes/origin/dev", "work")
    (primary / "a.py").write_text("x = 2\n", encoding="utf-8")
    return primary


@pytest.mark.parametrize("command", [
    "git restore -- a.py", "git restore --staged --worktree -- a.py", "git restore --source=HEAD -- a.py",
    "git restore -s HEAD -W -- a.py", "git checkout -- a.py", "git -C {primary} restore -- a.py",
    "git restore -- a.py scripts/hooks/primary-only",
])
def test_the_primary_may_restore_a_file_that_holds_what_is_published(repo, command):
    primary = _published(repo)
    (primary / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert worktreerules.bash_refusal(command.format(primary=primary), str(primary)) == ""


def test_the_primary_may_restore_a_file_that_equals_the_published_one_and_not_head(repo):
    primary, work, _ = repo
    (work / "a.py").write_text("x = 3\n", encoding="utf-8")
    git(work, "commit", "-qam", "chore: ahead")
    git(primary, "update-ref", "refs/remotes/origin/dev", "work")
    (primary / "a.py").write_text("x = 3\n", encoding="utf-8")
    assert worktreerules.bash_refusal("git restore -- a.py", str(primary)) == ""
    assert worktreerules.bash_refusal("git checkout -- a.py", str(primary)) == ""


@pytest.mark.parametrize("command", ["git restore -- a.py", "git checkout -- a.py", "git restore --staged -- a.py"])
def test_the_primary_may_not_restore_a_file_with_unpublished_changes(repo, command):
    primary = _published(repo)
    (primary / "a.py").write_text("x = 99\n", encoding="utf-8")
    said = worktreerules.bash_refusal(command, str(primary))
    assert "changes the primary checkout" in said and "origin/dev" in said


def test_the_primary_may_not_restore_a_file_whose_staged_copy_is_unpublished(repo):
    primary = _published(repo)
    (primary / "a.py").write_text("x = 99\n", encoding="utf-8")
    git(primary, "add", "a.py")
    (primary / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert worktreerules.bash_refusal("git restore --staged --worktree -- a.py", str(primary))


@pytest.mark.parametrize("command", [
    "git restore -- .", "git restore -- *.py", "git restore -- a.p?", "git restore -- ?.py", "git restore -- sub", "git restore -- sub/",
    "git restore -- ../work/a.py", "git restore -- ':(glob)**'", "git restore a.py", "git restore -p -- a.py",
    "git restore --source -- a.py", "git restore -- a.py missing.py", "git restore -- scripts", "git restore --", "git checkout -- .",
    "git checkout -- sub", "git checkout -f -- a.py", "git checkout work", "git checkout -b more",
    "git checkout work -- a.py", "git checkout -", "git restore -- .git/HEAD",
])
def test_the_primary_still_refuses_any_other_restore_or_checkout(repo, command):
    primary = _published(repo)
    (primary / "sub").mkdir()
    (primary / "sub" / "c.py").write_text("z = 1\n", encoding="utf-8")
    (primary / "a.py").write_text("x = 2\n", encoding="utf-8")
    assert worktreerules.bash_refusal(command, str(primary))


def test_a_worktree_listing_git_cannot_give_is_refused_with_gits_own_error(tmp_path, monkeypatch):
    monkeypatch.setattr(worktreerules, "checkouts", lambda _: (tmp_path, tmp_path))
    assert "not a git repository" in worktreerules.worktree_refusal(tmp_path / "task", tmp_path)


def _saved_on_a_branch(repo):
    """The primary as a run left it: `a.py` changed, `gone.py` deleted and `new.py` untracked; branch `work` holds `a.py` and `new.py` as
    they are and nothing published does."""
    primary, work, _ = repo
    (primary / "gone.py").write_text("g = 1\n", encoding="utf-8")
    git(primary, "add", "gone.py")
    git(primary, "commit", "-qm", "chore: a second file")
    (primary / "gone.py").unlink()
    for name, text in (("a.py", "x = 7\n"), ("new.py", "n = 1\n")):
        (work / name).write_text(text, encoding="utf-8")
        (primary / name).write_text(text, encoding="utf-8")
    git(work, "add", "a.py", "new.py")
    git(work, "commit", "-qm", "wip: saved")
    (work / "a.py").write_text("x = 8\n", encoding="utf-8")
    git(work, "commit", "-qam", "wip: the branch went on")
    return primary


@pytest.mark.parametrize("command", [
    "git restore -- a.py", "git restore --source=HEAD --staged --worktree -- a.py", "git checkout -- a.py", "git restore -- gone.py",
    "git clean -f -- new.py",
])
def test_the_primary_returns_to_clean_what_a_local_branch_holds(repo, command):
    primary = _saved_on_a_branch(repo)
    assert worktreerules.bash_refusal(command, str(primary)) == ""


def test_a_deletion_staged_in_the_primary_may_be_restored(repo):
    primary, _, _ = repo
    git(primary, "rm", "-q", "a.py")
    assert worktreerules.bash_refusal("git restore --staged --worktree -- a.py", str(primary)) == ""


@pytest.mark.parametrize("command", ["git restore -- a.py", "git clean -f -- new.py"])
def test_the_primary_discards_nothing_no_commit_holds(repo, command):
    primary = _saved_on_a_branch(repo)
    assert worktreerules.bash_refusal(command, str(primary)) == ""
    for name in ("a.py", "new.py"):
        (primary / name).write_text("only here\n", encoding="utf-8")
    said = worktreerules.bash_refusal(command, str(primary))
    assert "changes the primary checkout" in said and "commit" in said


@pytest.mark.parametrize("command", [
    "git clean -f", "git clean -fd -- new.py", "git clean -fx -- new.py", "git clean -f -- .", "git clean -f -- a.py new.py gone.py",
    "git clean -f new.py", "git clean -f -- *.py",
])
def test_the_primary_cleans_only_named_untracked_files_it_has_saved(repo, command):
    primary = _saved_on_a_branch(repo)
    assert worktreerules.bash_refusal("git clean -f -- new.py", str(primary)) == ""
    assert worktreerules.bash_refusal(command, str(primary))


def _tracked(primary, *names):
    """``names``, committed in the primary, each holding its own name."""
    for name in names:
        (primary / name).parent.mkdir(parents=True, exist_ok=True)
        (primary / name).write_text(f"{name}\n", encoding="utf-8")
    git(primary, "add", *names)
    git(primary, "commit", "-qm", "chore: more files")


def _link(at, to):
    """A link to the folder ``to``: a junction on Windows, which asks for no privilege."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(to), str(at))
    else:
        at.symlink_to(to, target_is_directory=True)


PUT_BACK = ["git restore -- d/f", "git checkout -- d/f", "git restore --source=HEAD --staged --worktree -- d/f"]


@pytest.mark.parametrize("command", PUT_BACK)
def test_a_restore_never_replaces_a_file_that_stands_where_a_folder_was(repo, command):
    primary, work, _ = repo
    _tracked(primary, "d/f")
    shutil.rmtree(primary / "d")
    (primary / "d").write_text("only here\n", encoding="utf-8")
    assert worktreerules.bash_refusal(command, str(primary))
    git(work, "checkout", "-q", "-b", "keep")
    (work / "d").write_text("only here\n", encoding="utf-8")
    git(work, "add", "d")
    git(work, "commit", "-qm", "wip: saved")
    assert worktreerules.bash_refusal("git clean -f -- d", str(primary)) == "", "once saved, the file in the way can be cleared"
    (primary / "d").unlink()
    assert worktreerules.bash_refusal(command, str(primary)) == ""


@pytest.mark.parametrize("command", PUT_BACK)
def test_a_restore_never_replaces_a_link_that_stands_where_a_folder_was(repo, command):
    primary, _, _ = repo
    _tracked(primary, "d/f", "e/f")
    (primary / "e" / "f").write_text("d/f\n", encoding="utf-8")
    git(primary, "commit", "-qam", "chore: the same content in both")
    shutil.rmtree(primary / "d")
    _link(primary / "d", primary / "e")
    assert worktreerules.bash_refusal(command, str(primary))


@pytest.mark.parametrize("command", ["git restore --source=HEAD --staged --worktree -- a.py", "git restore --staged -- a.py"])
def test_a_restore_never_drops_what_is_staged_below_the_file(repo, command):
    primary, _, _ = repo
    git(primary, "rm", "-q", "a.py")
    (primary / "a.py").mkdir()
    (primary / "a.py" / "n").write_text("only staged\n", encoding="utf-8")
    git(primary, "add", "a.py/n")
    shutil.rmtree(primary / "a.py")
    assert worktreerules.bash_refusal(command, str(primary))


def test_a_restore_never_drops_what_is_staged_where_the_folder_was(repo):
    primary, _, _ = repo
    _tracked(primary, "d/f")
    git(primary, "rm", "-q", "d/f")
    (primary / "d").write_text("only staged\n", encoding="utf-8")
    git(primary, "add", "d")
    (primary / "d").unlink()
    assert worktreerules.bash_refusal("git restore --source=HEAD --staged --worktree -- d/f", str(primary))


@pytest.mark.parametrize("source", ["--source=work", "-s work", "--source work", "--source=HEAD~0"])
def test_the_primary_is_restored_from_head_or_the_base_branch_only(repo, source):
    primary = _published(repo)
    assert worktreerules.bash_refusal(f"git restore {source} -- a.py", str(primary))
    for named in ("HEAD", "dev", "origin/dev"):
        assert worktreerules.bash_refusal(f"git restore --source={named} -- a.py", str(primary)) == ""


def test_content_a_clean_filter_leaves_out_is_not_saved(repo):
    primary, _, _ = repo
    git(primary, "config", "filter.strip.clean", "sed /only-here/d")
    (primary / "a.py").write_bytes(b"x = 9\n")
    git(primary, "commit", "-qam", "chore: known bytes")
    (primary / ".git" / "info").mkdir(exist_ok=True)
    (primary / ".git" / "info" / "attributes").write_text("a.py filter=strip\n", encoding="utf-8")
    assert worktreerules.bash_refusal("git restore -- a.py", str(primary)) == ""
    (primary / "a.py").write_bytes(b"x = 9\nonly-here\n")
    assert worktreerules.bash_refusal("git restore -- a.py", str(primary))


def test_a_restore_in_the_guarded_hook_is_allowed_for_a_published_file(repo):
    primary = _published(repo)
    assert bash("git restore -- a.py", primary) == ALLOWED
    (primary / "a.py").write_text("x = 99\n", encoding="utf-8")
    assert bash("git restore -- a.py", primary) == BLOCKED
