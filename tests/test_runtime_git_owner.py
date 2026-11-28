"""A runtime is built only from a checkout this account owns; git's refusal of another's is explained, never bypassed."""

from __future__ import annotations

import subprocess

import pytest

from poolhouse import runtime_git


def test_a_checkout_another_account_owns_is_refused_with_why_and_what_to_do(monkeypatch, tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True, env=runtime_git.environment())
    plain = runtime_git.environment
    # git's own switch for this check: it answers as it does for a checkout owned by another account
    monkeypatch.setattr(runtime_git, "environment", lambda: {**plain(), "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"})
    with pytest.raises(runtime_git.DeployError) as refused:
        runtime_git.git(tmp_path, "rev-parse", "HEAD")
    said = str(refused.value)
    assert "dubious ownership" not in said and "safe.directory" not in said
    assert str(tmp_path) in said and "another account" in said and "Administrators" in said
