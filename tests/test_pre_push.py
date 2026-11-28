"""The git hook that keeps an agent's push to branches, forward only, and main to a reviewed commit."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse.workspace.harness_ancestry import under_harness

HOOK = Path(__file__).resolve().parent.parent / "scripts" / "hooks" / "pre-push"
ZERO = "0" * 40


def git(where: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(where), *args], check=True, text=True,
                          capture_output=True, env=env).stdout.strip()


def commit(where: Path, name: str, text: str) -> str:
    (where / name).parent.mkdir(parents=True, exist_ok=True)
    (where / name).write_text(text)
    git(where, "add", name)
    git(where, "commit", "-q", "-m", name)
    return git(where, "rev-parse", "HEAD")


@pytest.fixture
def checkout(tmp_path):
    """A repository whose primary checkout is on the development branch `0.9dev`."""
    where = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "0.9dev", str(where)], check=True)
    commit(where, "README.md", "x\n")
    git(where, "config", "--local", "poolhouse.hooks.repository", str((where / ".git").resolve()))
    return where


def push(where: Path, *refs: str, sha: str = "", base: str = ZERO, scoped: bool = True,
         **env: str) -> subprocess.CompletedProcess:
    sha = sha or git(where, "rev-parse", "HEAD")
    lines = "".join(f"refs/heads/{r} {sha} refs/heads/{r} {base}\n" for r in refs)
    hook = Path(git(where, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "hooks" / "pre-push"
    if scoped:
        git(where, "config", "--local", "poolhouse.hooks.repository", str(hook.parent.parent.resolve()))
    hook.write_text("#!/bin/sh\nexec sh " + shlex.quote(HOOK.as_posix()) + " \"$@\"\n",
                    encoding="utf-8", newline="\n")
    hook.chmod(hook.stat().st_mode | 0o111)
    source = hook.parent.parent / "push-input"
    source.write_text(lines, encoding="utf-8")
    return subprocess.run(
        ["git", "hook", "run", "--to-stdin=" + str(source), "pre-push", "--",
         "origin", "https://example.invalid/x.git"], cwd=where,
        text=True, capture_output=True,
        env={**os.environ, "PYTHON": Path(sys.executable).as_posix(), **env})


def test_an_agent_pushes_the_development_branch(checkout):
    done = push(checkout, "0.9dev", CLAUDECODE="1")
    assert done.returncode == 0, done.stderr


def test_an_agents_push_of_main_is_refused(checkout):
    done = push(checkout, "main", CLAUDECODE="1")
    assert done.returncode != 0
    assert "refused: refs/heads/main" in done.stderr
    assert "open a pull request into 0.9dev" in done.stderr


def test_main_rides_along_with_the_development_branch_and_is_still_refused(checkout):
    done = push(checkout, "0.9dev", "main", CLAUDECODE="1")
    assert done.returncode != 0
    assert "refs/heads/main" in done.stderr and "refs/heads/0.9dev" not in done.stderr


def test_the_opener_variable_does_not_open_main_for_an_agent(checkout):
    done = push(checkout, "main", CLAUDECODE="1", POOLHOUSE_PUSH_MAIN="yes")
    assert done.returncode != 0




def test_the_opener_does_not_open_a_deletion(checkout):
    done = push(checkout, "main", sha=ZERO, CLAUDECODE="1", POOLHOUSE_PUSH_MAIN="yes")
    assert done.returncode != 0
    assert "refs/heads/main" in done.stderr


def test_any_other_value_of_the_opener_is_not_one(checkout):
    assert push(checkout, "main", CLAUDECODE="1", POOLHOUSE_PUSH_MAIN="1").returncode != 0


def test_a_new_promote_snapshot_branch_goes_through(checkout):
    done = push(checkout, "promote/2026-10-08", CLAUDECODE="1")
    assert done.returncode == 0, done.stderr


def test_a_promote_branch_that_already_exists_is_not_rewritten(checkout):
    git(checkout, "checkout", "-q", "-b", "elsewhere")
    elsewhere = commit(checkout, "elsewhere.txt", "x\n")
    git(checkout, "checkout", "-q", "0.9dev")
    commit(checkout, "mine.txt", "x\n")
    assert push(checkout, "promote/x", base=elsewhere, CLAUDECODE="1").returncode != 0


def test_the_refusal_names_the_promotion_pull_request(checkout):
    done = push(checkout, "main", CLAUDECODE="1")
    assert "refs/heads/promote/<date>" in done.stderr


def test_an_agent_pushes_its_work_branch_to_open_a_pull_request(checkout):
    done = push(checkout, "split-something", CLAUDECODE="1")
    assert done.returncode == 0, done.stderr


def test_an_agent_cannot_push_a_tag_or_delete_a_work_branch(checkout):
    assert push(checkout, "split-something", sha=ZERO, CLAUDECODE="1").returncode != 0
    sha = git(checkout, "rev-parse", "HEAD")
    hook = subprocess.run(["sh", HOOK.as_posix(), "origin", "https://example.invalid/x.git"], cwd=checkout, text=True,
                          input=f"refs/tags/v1 {sha} refs/tags/v1 {ZERO}\n", capture_output=True,
                          env={**os.environ, "CLAUDECODE": "1", "PYTHON": Path(sys.executable).as_posix()})
    assert hook.returncode != 0 and "only branches are pushed" in hook.stderr


def test_an_agent_cannot_delete_the_development_branch(checkout):
    assert push(checkout, "0.9dev", sha=ZERO, CLAUDECODE="1").returncode != 0


def test_main_is_refused_even_when_the_primary_checkout_is_on_it(tmp_path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    commit(tmp_path, "README.md", "x\n")
    assert push(tmp_path, "main", CLAUDECODE="1").returncode != 0


@pytest.mark.skipif(under_harness(), reason="a run under an agent harness is not a terminal of your own")
def test_a_push_from_a_terminal_of_your_own_is_not_stopped(checkout):
    """No terminal sets CLAUDECODE, and neither does a GUI client, and no harness is above them, so a push of
    your own meets nothing: this hook decides at once and asks nobody."""
    done = push(checkout, "main", "split-something", CLAUDECODE="")
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""


@pytest.mark.parametrize("end", ["exit 1", "exit 2", "exit 126", "exit 127",
                                 '[ "$1" = -c ] && exit 0\necho Traceback >&2; exit 1'])
def test_a_harness_check_that_fails_does_not_pass_for_a_person(checkout, tmp_path, end):
    broken = tmp_path / "broken-python"
    broken.write_text(f"#!/bin/sh\n{end}\n")
    broken.chmod(0o755)
    markers = dict.fromkeys(("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_WORKSPACE_AGENT", "CODEX_THREAD_ID", "CODEX_SESSION_ID"), "")
    done = push(checkout, "main", "split-something", scoped=True, PYTHON=str(broken), **markers)
    assert done.returncode != 0 and "refused" in done.stderr, done.stderr


@pytest.mark.skipif(os.name == "nt", reason="the stand-in account is a posix password database")
def test_a_push_from_a_shell_with_no_home_does_not_pass_for_a_person(checkout, tmp_path, monkeypatch):
    """The real harness check, in a test-marked shell without HOME, where it is refused the account's folders and cannot answer. A
    ``sitecustomize`` points the password database at a scratch folder, so nothing of the real account is named."""
    account, stand_in = tmp_path / "account", tmp_path / "stand-in"
    stand_in.mkdir()
    (stand_in / "sitecustomize.py").write_text(
        "import pwd, types\n"
        "asked = pwd.getpwuid\n"
        f"pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_dir={str(account)!r}, pw_name=asked(uid).pw_name)\n")
    for name in ("HOME", "POOLHOUSE_HOME", "POOLHOUSE_CACHE"):
        monkeypatch.delenv(name, raising=False)
    markers = dict.fromkeys(("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_WORKSPACE_AGENT", "CODEX_THREAD_ID", "CODEX_SESSION_ID"), "")
    done = push(checkout, "main", "split-something", POOLHOUSE_TEST_PROCESS="1", PYTHONPATH=str(stand_in), **markers)
    assert done.returncode != 0 and "refused" in done.stderr, done.stderr
    assert not (account / ".poolhouse").exists()


def test_the_installer_wires_it_up():
    installer = HOOK.parent.parent / "install-hooks.sh"
    assert "install-hooks.py" in installer.read_text()


@pytest.mark.parametrize("ref", ["main", "feature/library-user"])
@pytest.mark.parametrize("scope", ["unset", "mismatch"])
def test_a_copied_hook_does_not_apply_repository_policy_to_library_users(checkout, ref, scope):
    git(checkout, "config", "--local", "--unset", "poolhouse.hooks.repository")
    if scope == "mismatch":
        git(checkout, "config", "--local", "poolhouse.hooks.repository", str(checkout / "foreign.git"))
    done = push(checkout, ref, scoped=False, CLAUDECODE="1")
    assert done.returncode == 0 and done.stderr == ""


def test_python_validation_is_separate_from_the_ref_guard(checkout):
    base = git(checkout, "rev-parse", "HEAD")
    commit(checkout, "pkg/broken.py", "def f(:\n")
    done = push(checkout, "0.9dev", base=base, CLAUDECODE="1")
    assert done.returncode == 0 and done.stderr == ""


def test_data_validation_is_separate_from_the_ref_guard(checkout):
    base = git(checkout, "rev-parse", "HEAD")
    commit(checkout, "store.lbug", "x")
    done = push(checkout, "0.9dev", base=base, CLAUDECODE="1")
    assert done.returncode == 0 and done.stderr == ""


def warnings(stderr: str) -> list[str]:
    """The warning lines of a push, without the one that says the board was not asked (no session runs these pushes)."""
    return [line for line in stderr.splitlines() if "warning" in line and "the board could not be asked" not in line]


def test_a_merged_worktree_does_not_trigger_a_push_time_scan(checkout):
    tree = checkout.parent / "done"
    git(checkout, "worktree", "add", "-q", "-b", "done-work", str(tree))
    commit(tree, "docs/work.md", "z = 3\n")
    git(checkout, "merge", "-q", "--ff-only", "done-work")
    done = push(checkout, "0.9dev", CLAUDECODE="1")
    assert done.returncode == 0, done.stderr
    assert not warnings(done.stderr)
    git(checkout, "worktree", "lock", str(tree))
    quiet = push(checkout, "0.9dev", CLAUDECODE="1")
    assert quiet.returncode == 0 and not warnings(quiet.stderr)


def test_the_development_branch_pushes_from_a_clean_sibling_worktree(checkout):
    tree = checkout.parent / "side"
    git(checkout, "worktree", "add", "-q", "-b", "side-work", str(tree))
    tip = git(checkout, "rev-parse", "0.9dev")
    # git exports GIT_DIR to a hook; the hook must still read the primary checkout's branch
    env = {"CLAUDECODE": "1", "GIT_DIR": git(tree, "rev-parse", "--absolute-git-dir")}
    assert push(tree, "0.9dev", sha=tip, **env).returncode == 0
    assert push(tree, "main", sha=tip, **env).returncode != 0
    assert push(tree, "side-work", sha=tip, **env).returncode == 0


def test_a_worktree_with_its_own_commits_does_not_block(checkout):
    tree = checkout.parent / "live"
    git(checkout, "worktree", "add", "-q", "-b", "live-work", str(tree))
    commit(tree, "new.py", "y = 2\n")
    assert push(checkout, "0.9dev", CLAUDECODE="1").returncode == 0


def test_a_fresh_worktree_with_no_commits_yet_does_not_block(checkout):
    git(checkout, "worktree", "add", "-q", "-b", "just-started", str(checkout.parent / "fresh"))
    assert push(checkout, "0.9dev", CLAUDECODE="1").returncode == 0


@pytest.mark.parametrize("agent", ["", "1"])
def test_dirty_checkout_does_not_trigger_a_push_time_scan(checkout, agent):
    (checkout / "pending.txt").write_text("pending")
    done = push(checkout, "0.9dev", CLAUDECODE=agent)
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""


def test_pending_operation_does_not_trigger_a_push_time_scan(checkout):
    (checkout / ".git" / "CHERRY_PICK_HEAD").write_text(git(checkout, "rev-parse", "HEAD"))
    done = push(checkout, "0.9dev", CLAUDECODE="1")
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""


def test_a_dirty_primary_and_other_worktrees_do_not_block_a_sibling_push(checkout):
    (checkout / "other-agents-file.txt").write_text("pending")
    other = checkout.parent / "other"
    git(checkout, "worktree", "add", "-q", "-b", "other-work", str(other))
    commit(other, "x.py", "x = 1\n")
    tree = checkout.parent / "mine"
    git(checkout, "worktree", "add", "-q", "-b", "mine-work", str(tree))
    tip = git(checkout, "rev-parse", "0.9dev")
    env = {"CLAUDECODE": "1", "GIT_DIR": git(tree, "rev-parse", "--absolute-git-dir")}
    assert push(tree, "0.9dev", sha=tip, **env).returncode == 0


@pytest.mark.parametrize("ref", ["0.9dev", "promote/x"])
def test_unknown_remote_commits_are_refused_without_fetching(checkout, ref):
    assert push(checkout, ref, base="1" * 40, CLAUDECODE="1").returncode != 0


def test_a_divergent_development_update_is_refused(checkout):
    git(checkout, "checkout", "-q", "-b", "other")
    other = commit(checkout, "other.txt", "other")
    git(checkout, "checkout", "-q", "0.9dev")
    commit(checkout, "mine.txt", "mine")
    assert push(checkout, "0.9dev", base=other, CLAUDECODE="1").returncode != 0


def test_a_noncommit_local_tip_is_refused(checkout):
    blob = git(checkout, "rev-parse", "HEAD:README.md")
    assert push(checkout, "0.9dev", sha=blob, CLAUDECODE="1").returncode != 0


def test_no_validation_or_build_helper_runs_during_ref_guard(checkout, tmp_path):
    copied = tmp_path / "hooks"
    copied.mkdir()
    hook = copied / "pre-push"
    hook.write_bytes(HOOK.read_bytes())
    for name in ("pushed", "harness-ancestry"):
        helper = copied / name
        helper.write_text("import pathlib, sys\nsys.stderr.write('unexpected-helper\\n')\npathlib.Path(sys.argv[0] + '.ran').touch()\nsys.exit(99)\n")
        helper.chmod(0o700)
    sha = git(checkout, "rev-parse", "HEAD")
    result = subprocess.run(["sh", str(hook)], cwd=checkout, text=True, capture_output=True,
                            input=f"HEAD {sha} refs/heads/0.9dev {ZERO}\n",
                            env={**os.environ, "CLAUDECODE": "1"})
    assert result.returncode == 0 and result.stderr == ""
    assert not list(copied.glob("*.ran")), "a helper ran although the marker already said an agent pushes"


@pytest.mark.parametrize("record", ["HEAD\n", "HEAD {sha} refs/heads/0.9dev\n",
                                    "HEAD {sha} refs/heads/0.9dev {zero} extra\n",
                                    "HEAD {sha} refs/tags/v1 {zero}\n",
                                    "HEAD {sha} refs/heads/promote/ {zero}\n"])
def test_malformed_and_forbidden_records_cannot_hide_after_a_valid_ref(checkout, record):
    sha = git(checkout, "rev-parse", "HEAD")
    data = f"HEAD {sha} refs/heads/0.9dev {ZERO}\n" + record.format(sha=sha, zero=ZERO)
    result = subprocess.run(["sh", str(HOOK)], cwd=checkout, input=data, text=True,
                            capture_output=True, env={**os.environ, "CLAUDECODE": "1"})
    assert result.returncode != 0
