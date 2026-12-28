"""An agent's shell may not write git's hooks and config, the authority registry or touch the person folder; every refusal is
immediate and says why and what to do instead."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse import protectedwrites, worktreerules

GUARD = Path(__file__).resolve().parent.parent / "scripts" / "hooks" / "claude-bash-guard"


@pytest.fixture
def tree(tmp_path):
    for name in ("scripts/hooks/pre-push", "scripts/hooks/claude-bash-guard", "scripts/hooks/claude-edit-guard",
                 ".claude/settings.json", ".git/config", ".git/hooks/pre-push", "src/poolhouse/x.py", "docs/x.md",
                 "src/poolhouse/workspace/harness_ancestry.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    (tmp_path / "l").symlink_to(tmp_path / ".claude")
    (tmp_path / "hl").symlink_to(tmp_path / ".git" / "hooks")
    return tmp_path


def home_of(tree: Path) -> Path:
    """The home folder of the tests: beside the tree, so that the tree is not a folder above the person folder."""
    return tree.parent / f"{tree.name}-home"


NO_ACCEPT = "abc1234: needs review: no independent accept that still stands"


def why(command: str, tree: Path, released: str = NO_ACCEPT, environ: dict | None = None) -> str:
    """Why the command is refused when the release check answers ``released`` (empty: it may merge), else an empty string."""
    return protectedwrites.refusal(command, str(tree), lambda cwd, merge: released, environ or {"HOME": str(home_of(tree))})


WRITES_A_GUARD = [
    "printf x > .git/hooks/pre-push",
    "echo x >> .git/config",
    "echo x > ~/.gitconfig",
    "echo x > ~/.poolhouse/authority.json",
    "sed -i 's/person/delegated/' ~/.poolhouse/authority.json",
    "find . -delete",
    "chmod -R 000 .",
    "rm -rf .",
    "mv . /tmp/everything",
    "find . -exec echo {} \\; -delete",
    "find . -exec ./wc {} +",
    "find . -name x.pyc -o -type f -delete",
    "find . -name x.pyc -o -regex '.*push' -delete",
    "find . -type f ! -name '*.md' -exec rm {} \\;",
    "find . -type f -not -name '*.md' -delete",
    "find . -name '*.pyc' -or -type f -delete",
    "find . \\( -name '*.pyc' -o -name '*.orig' \\) -delete",
    "find . \\( -name '*.json' -o -name '*.js' \\) -delete",
    "chmod -R 000 .",
    "chmod -R a-x .",
    "chmod -R 644 .",
    "chmod -R -x .",
    "sed -i s/a/b/ .GIT/Hooks/Pre-Push",
    "echo x > ~/.Poolhouse/Authority.json",
    "echo x > hl/pre-commit",
]

TOUCHES_GIT_OR_GITHUB = [
    "git config core.hooksPath /dev/null",
    "git config --global core.hooksPath /tmp/hooks",
    "git config --local core.fsmonitor /tmp/x",
    "git config --unset core.hooksPath",
    "git -c core.hooksPath=/dev/null push origin dev",
    "git -c core.fsmonitor=/tmp/x status",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null git push origin dev",
    "env GIT_CONFIG_GLOBAL=/tmp/x git push origin dev",
    "gh pr merge 12 --squash",
    "gh pr merge --auto 12",
    "gh api -X PUT repos/o/r/rulesets/5 -f enforcement=disabled",
    "gh api --method DELETE repos/o/r/branches/main/protection",
    "gh api repos/o/r/rulesets -f name=x",
    "gh api -X POST repos/o/r/actions/secrets/X -f value=y",
    "gh api graphql -f query='mutation { deleteBranchProtectionRule(input: {}) { clientMutationId } }'",
    "gh secret set PYPI_API_TOKEN",
    "gh ruleset delete 1",
    "gh repo edit --visibility public",
    "gh auth token",
    "gh alias set --shell x 'rm -rf /'",
    "gh workflow run release.yml",
    "gh release create v1",
    "curl -X PUT https://api.github.com/repos/o/r/rulesets/1 -d '{}'",
]

TOUCHES_A_SECRET = [
    "cat ~/.poolhouse/node/client/board/agent-aaaaaa.token",
    "ls ~/.poolhouse/person",
    "cat $HOME/.poolhouse/person/harness-sessions.json",
    "ls ~/.Poolhouse/PERSON",
    "cd ~/.poolhouse && cat node/person/x",
    "grep -r token ~/.poolhouse/node/client",
]

MENTIONS_A_GUARD_IN_CODE = [
    "ruby -e 'File.write(\".git/hooks/pre-push\", \"\")'",
    "python3 - <<'EOF'\nopen('.git/hooks/pre-push','w').write('exit 0')\nEOF",
    "bash <<'EOF'\necho x > .git/hooks/pre-push\nEOF",
]


@pytest.mark.parametrize("command", [*WRITES_A_GUARD, *TOUCHES_GIT_OR_GITHUB, *MENTIONS_A_GUARD_IN_CODE])
def test_a_shell_form_that_widens_access_is_refused_and_says_what_to_do(command, tree):
    assert why(command, tree), command


@pytest.mark.parametrize("command", TOUCHES_A_SECRET)
def test_the_person_folder_and_the_tokens_are_not_read_or_listed(command, tree):
    assert why(command, tree, environ={"HOME": str(Path.home())}), command


def test_the_active_state_root_is_protected_where_it_is(tree):
    root = tree / "elsewhere"
    environ = {"HOME": str(home_of(tree)), "POOLHOUSE_HOME": str(root)}
    for command in (f"cat {root}/node/client/b/x.token", f"echo x > {root}/authority.json", f"ls {root}/person"):
        assert why(command, tree, environ=environ), command
    assert not why(f"ls {root}/sentinel", tree, environ=environ)


def test_a_schedules_stored_record_and_code_are_protected_like_the_authority_registry(tree, monkeypatch):
    """A stored job is a command that runs later outside every agent: no file tool or shell command of an agent writes it."""
    environ = {"HOME": str(home_of(tree))}
    root = tree / "elsewhere"
    moved = {**environ, "POOLHOUSE_HOME": str(root)}
    monkeypatch.setenv("POOLHOUSE_HOME", str(root))
    held = "s-20261127-00000000"
    for inside in (f"schedule/{held}/job.json", f"schedule/{held}/code/src/poolhouse/__init__.py", f"schedule/{held}", "schedule"):
        for path, found in ((f"{home_of(tree)}/.poolhouse/{inside}", environ), (f"{root}/{inside}", moved)):
            assert worktreerules.hard_edit_refusal([path], str(tree)), path
            assert protectedwrites.tool_refusal("mcp__files__write_file", {"path": path}, cwd=str(tree), environ=found), path
            assert why(f"echo x > {path}", tree, environ=found), path
            assert why(f"rm -rf {path}", tree, environ=found), path
    for command in (f"cat ~/.poolhouse/schedule/{held}/log", f"cat {root}/schedule/{held}/job.json"):
        assert not why(command, tree, environ=moved), command
    assert not protectedwrites.tool_refusal("Read", {"file_path": f"{root}/schedule/{held}/job.json"}, cwd=str(tree), environ=moved)
    assert why(f"python3 -c \"open('{home_of(tree)}/.poolhouse/schedule/{held}/job.json','w')\"", tree, environ=environ)
    assert not worktreerules.hard_edit_refusal([str(tree / "src" / "poolhouse" / "schedule" / "cli.py")], str(tree))
    assert not why("echo x > src/poolhouse/schedule/cli.py", tree, environ=moved)
    assert not why(f"echo x > {root}/schedules.txt", tree, environ=moved)


def test_a_script_file_that_names_a_guard_is_refused_when_it_is_run(tree):
    (tree / "evil.py").write_text("open('.git/hooks/pre-push', 'w').write('exit 0')\n", encoding="utf-8")
    (tree / "evil.sh").write_text("echo x > .git/hooks/pre-push\n", encoding="utf-8")
    (tree / "fine.py").write_text("print('hello')\n", encoding="utf-8")
    assert why("python3 evil.py", tree) and why("bash evil.sh", tree) and why("sh ./evil.sh", tree)
    assert not why("python3 fine.py", tree)


def test_a_link_to_a_guard_is_a_guard(tree):
    (tree / "link").symlink_to(tree / ".git" / "hooks" / "pre-push")
    assert why("echo x > link", tree) and why("sed -i s/a/b/ link", tree)


ALLOWED = [
    "cat scripts/hooks/claude-bash-guard",
    "grep -n exit scripts/hooks/pre-push",
    "sed -n 1,20p .claude/settings.json",
    "sed -n '1,5p' scripts/hooks/pre-push | head",
    "git log -p -- scripts/hooks/pre-push",
    "git diff HEAD -- .claude/settings.json",
    "git add scripts/hooks/pre-push",
    "scripts/hooks/harness-ancestry",
    "python3 scripts/hooks/harness-ancestry",
    "bash scripts/hooks/pre-push",
    "git status --short",
    "ls .claude scripts/hooks",
    "cp scripts/hooks/pre-push /tmp/pre-push.bak",
    "git commit -m 'fix: the pre-push hook and .git/hooks and ~/.poolhouse/person are named here'",
    "git config user.name someone",
    "git config --get core.hooksPath",
    "git config --list",
    "git push origin dev",
    "python3 -m pytest tests/test_pre_push.py",
    "poolhouse test all tests/test_bash_guard.py",
    "echo hi > /tmp/x",
    "cat > tests/test_x.py <<'EOF'\nimport pytest\nEOF",
    "sed -i s/a/b/ src/poolhouse/x.py docs/x.md",
    "python3 - <<'EOF'\nprint(1)\nEOF",
    "python3 -c 'print(1)'",
    "node -e 'console.log(1)'",
    "gh pr create --title x --body y",
    "gh pr view 3",
    "gh api repos/o/r/pulls",
    "gh api -X POST repos/o/r/issues/3/comments -f body=hi",
    "gh run list",
    "curl -s https://api.github.com/repos/o/r",
    "poolhouse-workspace authority show",
    "echo 'see .claude/settings.json' > notes.txt",
    "ls ~/.poolhouse",
    "rm -rf /tmp/scratch",
    "mv a b",
    "find . -name '*.pyc' -delete",
    "find . -type f -name '*.orig' -exec rm {} +",
    "git checkout -- .",
    "git restore .",
    "git restore --staged .",
    "git checkout origin/dev -- .",
    "git restore --source=HEAD~3 .",
    "gh workflow run ci.yml",
    "gh workflow run redteam.yml --ref 0.3dev",
    "python3 -c \"print(open('docs/x.md').read().count('.git/config'))\"",
    "cp /tmp/new-hook scripts/hooks/",
    "cp /tmp/x scripts/hooks/claude-session-end",
    "chmod +x scripts/hooks/claude-session-end",
    "chmod -R u+w build",
    "chmod 755 .",
    "rm -rf build dist",
    "rm -rf .claude/worktrees/old",
    "cd src && ls",
    "find . -name '*.py'",
    "HOME_COPY=$HOME; echo $HOME_COPY",
    "bash -c 'echo hello'",
    "eval 'echo hello'",
    "find . -name '*.py' -exec wc -l {} +",
    "find src -name '*.py' -exec grep -l foo {} +",
    "find . -name '*.py' -exec wc -l {} \\;",
    "find . -type f -exec grep -l foo {} \\; -exec wc -l {} \\;",
    "find . -name '*.py' -exec wc -l {} + | tail -1",
    "find docs src/poolhouse -name '*.py' -exec wc -l {} +",
    "find build ! -name '*.md' -delete",
    "find . -name '*.py' -o -name '*.md' -exec wc -l {} +",
    "find src -name '*.py' -exec wc -l {} +",
    "find . -name '*.pyc' -delete",
    "find -L docs -type f -exec wc -l {} +",
    "mv foo.txt .",
    "mv foo.txt src/",
    "mv -t src foo.txt",
    "mv foo.txt scripts/hooks/note.md",
    "git mv a.txt .",
    "chmod -R u+w .",
    "chmod -R +x .",
    "chmod -R 755 .",
    "chmod -R go-w .",
    "chmod -R u+w .claude scripts",
    "echo x > l/notes.txt",
    "sed -i 's/exit 0/exit 1/' scripts/hooks/pre-push",
    "sed -i.bak -e 's/a/b/' scripts/hooks/claude-bash-guard",
    "sed -i s/a/b/ scripts/hooks/claude-tool-guard",
    "perl -pi -e 's/a/b/' scripts/hooks/claude-edit-guard",
    "cat > scripts/hooks/claude-bash-guard",
    "echo x >> scripts/hooks/claude-edit-guard",
    "echo x >| scripts/hooks/pre-push",
    "echo x | tee -a .claude/settings.json",
    "cp /tmp/x .claude/settings.json",
    "cp -f /tmp/x .claude/settings.local.json",
    "install -m 755 /tmp/x scripts/hooks/pre-push",
    "mv /tmp/x scripts/hooks/pre-push",
    "mv scripts/hooks/pre-push /tmp/gone",
    "rm scripts/hooks/pre-push",
    "rm -rf scripts/hooks",
    "rm -rf .claude",
    "chmod 000 scripts/hooks/pre-push",
    "truncate -s0 .claude/settings.local.json",
    "dd if=/tmp/x of=scripts/hooks/pre-push",
    "cp /tmp/x .claude/agents/branch-worker.md",
    "cp /tmp/x ~/.claude/settings.json",
    "cd scripts/hooks && sed -i s/a/b/ pre-push",
    "cd .claude; echo x > settings.json",
    "bash -c 'echo x > scripts/hooks/pre-push'",
    "sh -c \"sed -i s/a/b/ .claude/settings.json\"",
    "git checkout origin/dev -- scripts/hooks/pre-push",
    "git rm scripts/hooks/pre-push",
    "find scripts/hooks -name pre-push -delete",
    "find .claude -type f -exec rm {} \\;",
    "find . -name '*.json' -delete",
    "rm -r scripts",
    "cp /tmp/pre-push scripts/hooks/",
    "git restore -s origin/dev scripts",
    "git rm -r scripts/hooks",
    "mv scripts /tmp/scripts",
    "git mv scripts/hooks/pre-push /tmp/gone",
    "find .claude -delete",
    "find docs .claude -delete",
    "find -L docs scripts -exec rm {} +",
    "chmod -R u-x scripts",
    "chmod -R u+w .claude/settings.json",
    "echo x > .Claude/settings.json",
    "cp /tmp/x Scripts/Hooks/Claude-Bash-Guard",
    "echo x > l/settings.local.json",
    "cp /tmp/x l/agents/new.md",
    "cd l && echo x > settings.local.json",
    "python3 -c \"open('scripts/hooks/pre-push','w').write('exit 0')\"",
    "node -e \"require('fs').writeFileSync('.claude/settings.json','')\"",
    "perl -e 'open F, \">scripts/hooks/claude-bash-guard\"'",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_ordinary_commands_that_name_a_guard_or_the_person_folder_are_not_refused(command, tree):
    assert not why(command, tree), command


def test_merging_a_pull_request_is_refused_with_the_reason_of_the_release_check_and_allowed_when_it_has_none(tree):
    refused = why("gh pr merge 12 --squash", tree)
    assert "refused to an agent" in refused and "land-review" in refused and NO_ACCEPT in refused
    assert not why("gh pr merge 12 --squash", tree, released="")
    assert why("gh api -X PUT repos/o/r/rulesets/5 -f x=y", tree, released="")


def test_the_release_check_is_asked_only_about_a_merge_and_from_the_folder_the_command_runs_in(tree):
    asked = []
    for command in ("git status", "gh pr view 3", "gh pr create --title x", "git push origin dev", "git merge --ff-only work"):
        assert not protectedwrites.refusal(command, str(tree), lambda cwd, merge: asked.append(cwd) or "", {"HOME": str(home_of(tree))})
    assert asked == []
    (tree / "src").mkdir(exist_ok=True)
    assert not protectedwrites.refusal("cd src && gh pr merge 3", str(tree), lambda cwd, merge: asked.append(cwd) or "",
                                       {"HOME": str(home_of(tree))})
    assert asked == [str(tree / "src")]


def test_the_guard_script_refuses_the_bypasses_the_review_found(tree):
    for command in ("sed -i s/a/b/ .git/hooks/pre-push", "git -c core.hooksPath=/dev/null push origin dev",
                    "gh pr merge 1", "bash -c 'cat > .git/config'"):
        done = subprocess.run([sys.executable, str(GUARD)], text=True, capture_output=True,
                              env={k: v for k, v in os.environ.items() if k != "POOLHOUSE_GUARD"},
                              input=json.dumps({"tool_name": "Bash", "cwd": str(tree), "tool_input": {"command": command}}))
        assert done.returncode == 2 and "blocked:" in done.stderr, command


def test_the_edit_rules_refuse_what_the_file_tools_may_not_write(tree):
    for path in (".git/hooks/pre-push", ".git/config"):
        assert worktreerules.hard_edit_refusal([path], str(tree)), path
    assert not worktreerules.hard_edit_refusal(["src/poolhouse/x.py", "AGENTS.md", ".claude/agents/branch-worker.md",
                                                "src/poolhouse/workspace/harness_ancestry.py", "src/poolhouse/credentials/__init__.py",
                                                ".claude/commands/x.md", "scripts/hooks/pre-push"], str(tree))


READS_THE_RECORD = [
    "cat < ~/.poolhouse/person/key",
    "while read line; do echo $line; done < ~/.poolhouse/person/key",
    "grep -r . ~/.poolhouse",
    "grep -rn token ~/.poolhouse/",
    "grep -R token ~/.poolhouse/node",
    "grep --recursive token ~/.poolhouse",
    "rg token ~/.poolhouse",
    "find ~/.poolhouse -type f -exec cat {} +",
    "find ~ -path '*poolhouse/person*' -type f -exec cat {} +",
    "find ~/.poolhouse -type f | xargs cat",
    "tar cf - ~/.poolhouse | base64",
    "cp -r ~/.poolhouse /tmp/x",
    "rsync -a ~/.poolhouse/ /tmp/x",
    "cd ~/.poolhouse && rg token",
    "cd ~/.poolhouse; grep -r token .",
    "bash -c 'grep -r token ~/.poolhouse'",
    "grep -r KEY ~",
    "cp -r ~ /tmp/x",
    "cd ~ && grep -r KEY",
    "cd ~ && rg --hidden KEY",
    "cd -P ~ && grep -r KEY",
    "cd -- ~ && grep -r KEY",
    "find ~ -name key | xargs cat",
    "cat $(find ~ -name key)",
    "cd -P ~/.poolhouse && cat person/key",
    "cd -L ~/.poolhouse && cat person/key",
    "cd -- ~/.poolhouse && cat person/key",
    "cd -P ~/.poolhouse && rg KEY",
    "tar czf x.tgz -C ~ .poolhouse",
    "find ~ -name '*.py' -o -name key | xargs cat",
    "find ~ ! -name '*.py' | xargs cat",
    "find ~ -name '*.py' , -name key | xargs cat",
    "find ~/.poolhouse -name '*.py' -exec cat {} +",
    "find ~/.poolhouse -print -name x.py | xargs cat",
    "find ~/.poolhouse -print0 -name x.py | xargs -0 cat",
    "find ~/.poolhouse -ls -name x.py | xargs cat",
    "find ~/.poolhouse -fprint /dev/stdout -name x.py | xargs cat",
    "cat $(find ~/.poolhouse -print -name x.py)",
    "find ~/.poolhouse -name '*.py' $(echo -o -print) | xargs cat",
    "find ~/.poolhouse -name '*.py' $X | xargs cat",
    "find ~/.poolhouse -name '*.py' {-o,-print} | xargs cat",
    "find ~/.poolhouse -name $X.py | xargs cat",
    "find ~/.poolhouse -name $(echo key -o -name x).py | xargs cat",
    "find ~/.poolhouse $S -name x.py | xargs cat",
    "echo -o -print | xargs find ~/.poolhouse -name x.py | xargs cat",
    "cd ~/.poolhouse && echo -n | xargs grep -r KEY", "cd ~/.poolhouse && echo -n | xargs rg KEY",
    "cd ~/.poolhouse && echo | xargs find | xargs cat", "echo -exec cat {} + | xargs find ~/.poolhouse -name x.py",
]


@pytest.mark.parametrize("command", READS_THE_RECORD)
def test_a_command_that_reads_the_person_folder_or_the_tokens_through_a_redirect_or_a_folder_above_them_is_refused(tree, command):
    (home_of(tree) / ".poolhouse" / "person").mkdir(parents=True, exist_ok=True)
    assert why(command, tree), command


@pytest.mark.parametrize("command", [
    "ls ~/.poolhouse",
    "ls -ltr ~/.poolhouse",
    "ls -R src",
    "tree",
    "find ~/.poolhouse/node -name '*.log'",
    "rm -rf ~/.poolhouse/node",
    "mkdir -p ~/.poolhouse/node",
    "poolhouse-node --state ~/.poolhouse/node",
    "tar -C ~ -czf x.tgz Documents",
    "cd ~ && grep -r KEY src",
    "cd -P src && grep -r VALUE .",
    "cd ~/.poolhouse && ls",
    "du -sh ~/.poolhouse",
    "cat ~/.poolhouse/sentinel/events.log",
    "grep -r foo ~/projects",
    "grep foo src/poolhouse/x.py",
    "find ~ -name '*.py'",
    "find src -name '*.py' -exec wc -l {} +",
    "cat < src/poolhouse/x.py",
    "cd src && grep -r VALUE .",
    "git status",
    "f=$(find ~/.poolhouse -name server-context.cpp | head -1); grep -n n_ctx \"$f\"",
    "find ~ -name '*.py' | xargs wc -l",
    "f=$(find ~/.poolhouse -name server-context.cpp 2>/dev/null | head -1)",
])
def test_reading_what_is_not_the_person_folder_stays_allowed(tree, command):
    (home_of(tree) / ".poolhouse" / "person").mkdir(parents=True, exist_ok=True)
    assert not why(command, tree), command


@pytest.mark.parametrize("command", [
    "cat link/../key",
    "cat ./link/../key",
    "head -c 9 link/../key",
    "cd -P link/.. && cat key",
    "grep -r k link/..",
])
def test_a_link_is_followed_before_a_parent_step_collapses_in_a_shell_path(tree, command):
    record = home_of(tree) / ".poolhouse" / "person"
    (record / "inside").mkdir(parents=True, exist_ok=True)
    (record / "key").write_text("k")
    (tree / "key").write_text("not a secret")
    (tree / "link").symlink_to(record / "inside", target_is_directory=True)
    assert why(command, tree), command
    assert not why("cat key", tree)


def test_a_path_that_differs_only_in_case_is_the_same_guard_and_the_same_secret():
    assert protectedwrites.guarded("/r/.GIT/Hooks/pre-push")
    assert protectedwrites.secret("/home/me/.Poolhouse/Person/key")
    assert not protectedwrites.guarded("/r/.claude/worktrees/x")


def test_the_hook_settings_and_wiring_stay_open_to_the_file_tools_of_an_agent():
    """An agent changes the repository's own files, since review covers them; git's hooks and config and the authority registry
    stay closed."""
    for path in (".claude/settings.json", ".claude/agents/branch-worker.md", "scripts/hooks/claude-bash-guard",
                 "scripts/hooks/workspace_hook.py", "scripts/hooks/a-hook-added-next-year", ".codex/config.toml", ".mcp.json",
                 "scripts/hooks/harness-ancestry", "scripts/hooks/claude-harness-bind", "scripts/release-key",
                 "src/poolhouse/workspace/harness_ancestry.py", "src/poolhouse/credentials/__init__.py", "scripts/dev-branch-rule"):
        assert not protectedwrites.guarded(f"/r/{path}"), path
    for path in (".git/hooks/pre-push", ".git/config", ".git/packed-refs", ".gitconfig", ".poolhouse/authority.json"):
        assert protectedwrites.guarded(f"/r/{path}"), path


@pytest.mark.parametrize("command", [*WRITES_A_GUARD, *TOUCHES_GIT_OR_GITHUB, *TOUCHES_A_SECRET, *MENTIONS_A_GUARD_IN_CODE])
def test_every_refusal_is_automatic_and_says_it_is_refused_to_an_agent_and_asks_for_no_person(command, tree):
    reason = why(command, tree, environ={"HOME": str(Path.home())} if command in TOUCHES_A_SECRET else None)
    assert "refused to an agent" in reason, (command, reason)
    assert not re.search(r"a person|person's|person at|person record|terminal|approval|approve", reason, re.I), (command, reason)


THROUGH_ENV = [
    "env -u FOO rm .git/hooks/pre-push",
    "env -C . rm .git/hooks/pre-push",
    "env -C .git rm hooks/pre-push",
    "env -S 'rm .git/hooks/pre-push'",
    "env -iS 'FOO=1 rm .git/hooks/pre-push'",
    "env -u FOO git config core.hooksPath /tmp/x",
    "env -u FOO gh repo delete a/b --yes",
    "FOO+=1 rm .git/hooks/pre-push",
]


@pytest.mark.parametrize("command", THROUGH_ENV)
def test_a_command_that_env_starts_is_read_like_any_other(command, tree):
    assert why(command, tree)


def test_reading_a_command_line_costs_milliseconds(tree):
    import time
    commands = ["git status --short", "poolhouse test all tests/test_authority.py --no-reuse",
                "git commit -q -F - <<'EOF'\nfix: x\nEOF", "python3 - <<'EOF'\nprint(1)\nEOF",
                "find . -name '*.pyc' -delete", "grep -rn authority src docs | head -50", "cp a b && rm -rf build dist"]
    began = time.perf_counter()
    for _ in range(20):
        for command in commands:
            why(command, tree)
    assert (time.perf_counter() - began) / (20 * len(commands)) < 0.02
