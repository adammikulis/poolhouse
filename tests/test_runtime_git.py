"""The one local git runner: what it runs git in, what a call of it may not do, and that a saved diff is git's own bytes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from poolhouse import runtime_git, trees


def _plain(where: Path, *words: str) -> str:
    done = subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false",
                           *words], capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _plain(root, "init", "-q", "-b", "dev")
    (root / "notes.txt").write_bytes(b"one\r\ntwo\r\n")
    _plain(root, "add", "notes.txt")
    _plain(root, "commit", "-qm", "first")
    return root


def test_the_closed_environment_inherits_nothing_and_allows_no_transport(monkeypatch):
    for name in ("OPENAI_API_KEY", "HOME", "GIT_DIR", "GIT_CONFIG_COUNT", "GIT_PROXY_COMMAND", "LD_PRELOAD"):
        monkeypatch.setenv(name, "synthetic")
    env = runtime_git.environment()
    assert not {"OPENAI_API_KEY", "HOME", "GIT_DIR", "GIT_CONFIG_COUNT", "GIT_PROXY_COMMAND", "LD_PRELOAD"} & env.keys()
    assert env["GIT_ALLOW_PROTOCOL"] == "" and env["GIT_TERMINAL_PROMPT"] == "0"


def test_the_account_environment_keeps_how_the_account_reaches_git_and_drops_what_selects_a_repository(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    reaches = {"GIT_SSH_COMMAND": "s", "GIT_ASKPASS": "a", "GIT_SSL_CAINFO": "c", "GIT_CONFIG_COUNT": "1",
               "GIT_CONFIG_KEY_0": "http.proxy", "GIT_CONFIG_VALUE_0": ""}
    selects = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_CONFIG_PARAMETERS"}
    for name, value in (*reaches.items(), *((name, "synthetic") for name in selects)):
        monkeypatch.setenv(name, value)
    env = runtime_git.environment(account=True, protocols="file")
    assert env["GIT_AUTHOR_NAME"] == "t" and env["GIT_ALLOW_PROTOCOL"] == "file"
    assert {name: env.get(name) for name in reaches} == reaches and not selects & env.keys()


def test_a_call_runs_no_hook_of_the_repository(repo, tmp_path):
    marker = tmp_path / "hook-ran"
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\n: > '{marker.as_posix()}'\n", newline="\n")
    hook.chmod(0o755)
    runtime_git.git(repo, "checkout", "-q", "-b", "other")
    assert not marker.exists()


def test_a_call_that_reads_commits_says_nothing_on_stderr(repo):
    done = runtime_git.run(repo, "rev-list", "--count", "HEAD")
    assert (done.returncode, done.stderr) == (0, "")


def test_a_git_that_does_not_answer_is_a_result_and_a_named_error(tmp_path, monkeypatch):
    def stall(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(runtime_git.subprocess, "run", stall)
    assert runtime_git.run(tmp_path, "status", timeout=3).returncode == 124
    with pytest.raises(runtime_git.DeployError, match="git status did not answer in 3 seconds"):
        runtime_git.git(tmp_path, "status", timeout=3)


def test_the_saved_diff_of_a_tree_is_byte_for_byte_what_git_wrote(repo):
    (repo / "notes.txt").write_bytes(b"one\r\nthree \xff\r\n")
    written = trees.salvage(repo, repo, {"branch": "dev", "head": _plain(repo, "rev-parse", "HEAD")})
    saved = next(path for path in written if path.name.endswith(".dirty.diff"))
    assert b"+three \xff\r\n" in saved.read_bytes()
