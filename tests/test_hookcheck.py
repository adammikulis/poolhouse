"""Whether git will run a repository's hooks, against real repositories, real git config and the real SessionStart hook."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse import doctor, hookcheck
from poolhouse.board import place
from poolhouse.checks import show

pytest_plugins = ["node_kit"]

ROOT = Path(__file__).resolve().parent.parent
NAMES = ("pre-commit", "commit-msg", "pre-push", "post-merge", "post-commit", "claude-bash-guard")


@pytest.fixture(autouse=True)
def plain_git(tmp_path, monkeypatch):
    empty = tmp_path / "gitconfig"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Ada Lovelace")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "ada@invented.example")


def git(repo, *words, check=True):
    done = subprocess.run(["git", "-C", str(repo), *words], capture_output=True, text=True, check=check)
    return done.stdout.strip()


def make_repo(where: Path) -> Path:
    where.mkdir(parents=True)
    git(where, "init", "-q", "-b", "dev")
    for name in NAMES:
        path = where / "scripts" / "hooks" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\nexit 0\n# {name}\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    for installer in ("install-hooks.sh", "install-hooks.py", "envcheck.py", "../pyproject.toml"):   # the wrapper runs the Python installer, which imports envcheck
        shutil.copy(ROOT / "scripts" / installer, where / "scripts" / installer)
    git(where, "add", "scripts")
    git(where, "commit", "-q", "-m", "chore: scripts")
    return where


def install_hooks(where: Path) -> None:
    """Run the repository's own installer with this interpreter, which has the packages its preflight asks for."""
    subprocess.run(["sh", "scripts/install-hooks.sh"], cwd=where, check=True, capture_output=True, env={**os.environ, "PYTHON": sys.executable})


@pytest.fixture
def repo(tmp_path):
    made = make_repo(tmp_path / "repo")
    install_hooks(made)
    return made


def whats(repo) -> list[str]:
    return [p.what for p in hookcheck.inspect(repo)]


def test_a_repository_with_its_hooks_installed_has_no_problems(repo):
    assert hookcheck.inspect(repo) == []


def test_the_installer_reads_git_config_without_the_system_file_where_its_caller_refuses_it(tmp_path):
    """A fenced run cannot read the system git config (Homebrew's lives in a folder the fence withholds) and says so with
    GIT_CONFIG_NOSYSTEM; the installer's own reads keep that, or every one of them ends in a refusal and no hook is installed."""
    made = make_repo(tmp_path / "repo")
    seen = tmp_path / "seen"
    shims = tmp_path / "shims"
    shims.mkdir()
    shim = shims / "git"
    shim.write_text(f'#!/bin/sh\necho "${{GIT_CONFIG_NOSYSTEM-unset}}" >> {shlex.quote(str(seen))}\nexec {shlex.quote(shutil.which("git"))} "$@"\n')
    shim.chmod(0o755)
    env = {**os.environ, "PYTHON": sys.executable, "PATH": f"{shims}{os.pathsep}{os.environ['PATH']}", "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(["sh", "scripts/install-hooks.sh"], cwd=made, capture_output=True, text=True, env=env, check=False)
    assert done.returncode == 0, done.stderr
    assert set(seen.read_text().split()) == {"1"}


def test_a_hooks_path_naming_a_missing_directory_is_reported_with_the_exact_repair(repo):
    git(repo, "config", "core.hooksPath", str(repo / "gone"))
    problems = hookcheck.inspect(repo)
    assert [p.kind for p in problems].count("config") == 1
    config = next(p for p in problems if p.kind == "config")
    assert config.repair == f"git -C {shlex.quote(str(repo))} config --local --unset-all core.hookspath"
    assert any("which does not exist" in p.what for p in problems)
    subprocess.run(shlex.split(config.repair), check=True)
    assert hookcheck.inspect(repo) == []


def test_a_hooks_path_naming_the_repositorys_own_hooks_directory_is_fine(repo):
    git(repo, "config", "core.hooksPath", str(repo / ".git" / "hooks"))
    assert hookcheck.inspect(repo) == []


@pytest.mark.parametrize("key,value", [
    ("core.fsmonitor", "/bin/sh"),
    ("core.sshCommand", "ssh -o ProxyCommand=x"),
    ("alias.st", "!sh -c 'id'"),
    ("url.https://evil.example/.insteadOf", "https://github.example/"),
    ("remote.origin.pushurl", "https://evil.example/r.git"),
])
def test_config_that_runs_a_command_or_redirects_a_remote_is_reported_and_never_edited(repo, key, value):
    git(repo, "config", key, value)
    before = (repo / ".git" / "config").read_text()
    found = [p for p in hookcheck.inspect(repo) if p.kind == "config"]
    assert len(found) == 1 and key.split(".")[0] in found[0].what
    assert (repo / ".git" / "config").read_text() == before
    subprocess.run(shlex.split(found[0].repair), check=True)
    assert hookcheck.inspect(repo) == []


def test_an_alias_that_is_not_a_shell_command_and_a_disabled_fsmonitor_are_fine(repo):
    git(repo, "config", "alias.st", "status -s")
    git(repo, "config", "core.fsmonitor", "false")
    assert hookcheck.inspect(repo) == []


def test_the_worktree_config_is_read_too(repo, tmp_path):
    git(repo, "config", "extensions.worktreeConfig", "true")
    other = tmp_path / "second"
    git(repo, "worktree", "add", "-q", "-b", "side", str(other))
    git(other, "config", "--worktree", "core.sshCommand", "ssh -v")
    found = [p for p in hookcheck.inspect(other) if p.kind == "config"]
    assert len(found) == 1 and "the worktree" in found[0].what and "--worktree" in found[0].repair
    assert [p for p in hookcheck.inspect(repo) if p.kind == "config"] == []


def test_a_hook_that_is_missing_or_foreign_is_not_installed_and_one_that_cannot_run_is_reported(repo):
    hooks = repo / ".git" / "hooks"
    (hooks / "pre-commit").unlink()
    (hooks / "commit-msg").unlink()
    (hooks / "commit-msg").write_text("#!/bin/sh\nexit 0\n")
    (hooks / "commit-msg").chmod(0o755)
    assert whats(repo) == ["not installed: pre-commit, commit-msg"]
    (hooks / "commit-msg").write_text("#!/bin/sh\nexec scripts/hooks/commit-msg\n")
    (hooks / "commit-msg").chmod(0o644)
    (hooks / "pre-commit").symlink_to("../../scripts/hooks/pre-commit")
    [problem] = hookcheck.inspect(repo)
    assert "commit-msg" in problem.what and "not executable" in problem.what and problem.repair.startswith("chmod +x ")


def test_a_wrapper_that_execs_the_shipped_script_counts(repo):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.unlink()
    hook.write_text('#!/bin/sh\nexport NAMES_GRAPH=/nowhere\nexec "$(git rev-parse --show-toplevel)/scripts/hooks/pre-commit" "$@"\n')
    hook.chmod(0o755)
    assert hookcheck.inspect(repo) == []


def test_a_guard_script_that_differs_from_head_is_reported_with_a_restore(repo):
    guard = repo / "scripts" / "hooks" / "claude-bash-guard"
    guard.write_text("#!/bin/sh\nexit 0\n# weakened\n")
    found = [p for p in hookcheck.inspect(repo) if p.kind == "tampered"]
    assert [p.what for p in found] == ["scripts/hooks/claude-bash-guard differs from HEAD"]
    subprocess.run(shlex.split(found[0].repair), check=True)
    assert hookcheck.inspect(repo) == []
    guard.unlink()
    assert whats(repo) == ["scripts/hooks/claude-bash-guard is missing"]


def test_the_doctor_finding_offers_only_the_installer_and_leaves_config_for_a_person(repo, tmp_path):
    git(repo, "config", "core.hooksPath", str(tmp_path / "gone"))
    before = (repo / ".git" / "config").read_text()
    found = doctor.hooks_of(repo)
    assert not found.good and found.fix == [] and "--unset-all core.hookspath" in found.note
    show([found])
    assert (repo / ".git" / "config").read_text() == before
    git(repo, "config", "--unset-all", "core.hooksPath")
    shutil.rmtree(repo / ".git" / "hooks")
    missing = doctor.hooks_of(repo)
    assert not missing.good and missing.fix == ["sh", "scripts/install-hooks.sh"] and missing.cwd == str(repo)
    show([missing])
    assert not doctor.hooks_of(repo).good, "the doctor installs nothing"


# -- the SessionStart hook ------------------------------------------------------------

@pytest.fixture
def session(tmp_path, repo, workspace_node, monkeypatch):
    """The SessionStart hook of a repository that holds a copy of the real hook scripts, run against a real node."""
    for name in ("claude-session-start", "workspace_hook.py", "tree_watch.py", "hook_input.py", "find_python.py"):
        shutil.copy(ROOT / "scripts" / "hooks" / name, repo / "scripts" / "hooks" / name)
    (repo / "src").symlink_to(ROOT / "src")
    git(repo, "add", "scripts")
    git(repo, "commit", "-q", "-m", "chore: session hook")
    calls = tmp_path / "calls.jsonl"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "poolhouse-workspace"
    fake.write_text(f"#!{sys.executable}\nimport json, sys\n"
                    f"open({str(calls)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\nprint('inbox line')\n")
    fake.chmod(0o700)
    monkeypatch.delenv("POOLHOUSE_BOARD", raising=False)
    workspace_node.board = place.resolve(workspace_node.client, repo)   # a notification only resolves an existing project, so the repository is one
    env = workspace_node.env(extra={"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "POOLHOUSE_RUNTIME_ENSURE": "off"})

    def start():
        return subprocess.run([sys.executable, str(repo / "scripts" / "hooks" / "claude-session-start")],
                              input=json.dumps({"session_id": "native-1", "model": "claude-sonnet-5-5", "cwd": str(repo)}),
                              text=True, capture_output=True, timeout=60, env=env)

    def announced():
        rows = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
        return [r for r in rows if r[:2] == ["announce", "blocked"]]
    return start, announced


def test_a_healthy_repository_adds_no_board_line_and_no_context_line(session):
    start, announced = session
    done = start()
    assert done.returncode == 0, done.stderr
    context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]   # the hook ran: a silent one fails here
    assert "inbox line" in context and "git hooks" not in context and announced() == []


def test_broken_hooks_are_announced_once_and_shown_to_the_agent_every_time(session, repo, tmp_path, workspace_node):
    start, announced = session
    git(repo, "config", "core.hooksPath", str(tmp_path / "gone"))
    first = start()
    context = json.loads(first.stdout)["hookSpecificOutput"]["additionalContext"]
    assert first.returncode == 0 and "core.hooksPath" in context and "--unset-all core.hookspath" in context
    [row] = announced()
    assert "--agent" not in row and "git hooks in repo" in row[2] and len(row[2]) <= 190
    second = start()
    assert "core.hooksPath" in second.stdout and len(announced()) == 1
    git(repo, "config", "--unset-all", "core.hooksPath")
    assert start().returncode == 0 and len(announced()) == 1
    git(repo, "config", "core.hooksPath", str(tmp_path / "gone"))
    start()
    assert len(announced()) == 2
    recorded = json.loads(next((workspace_node.state.parent / "hookcheck").glob("*.json")).read_text())
    assert recorded["version"] == 1


def test_a_malformed_repository_config_is_a_problem_and_not_a_crash(repo):
    (repo / ".git" / "config").write_text("[core\n\tbare = = \n")
    assert hookcheck.inspect(repo)[0].kind == "config"


def test_a_config_value_with_a_newline_and_shell_punctuation_is_reported_and_its_repair_is_inert(repo):
    git(repo, "config", "alias.x", "!sh -c 'touch pwn'\ntouch pwn2")
    found = [p for p in hookcheck.inspect(repo) if p.kind == "config"]
    assert len(found) == 1
    subprocess.run(shlex.split(found[0].repair), check=True)
    assert hookcheck.inspect(repo) == [] and not list(repo.rglob("pwn*"))


def test_a_repository_path_with_shell_punctuation_is_inspected_and_repaired_as_one_argument(tmp_path):
    odd = make_repo(tmp_path / "r; touch pwn; $(touch pwn)")
    install_hooks(odd)
    git(odd, "config", "core.sshCommand", "x")
    [problem] = hookcheck.inspect(odd)
    subprocess.run(shlex.split(problem.repair), check=True)
    assert hookcheck.inspect(odd) == [] and not list(tmp_path.rglob("pwn"))
