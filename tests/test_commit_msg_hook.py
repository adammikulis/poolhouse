"""The commit-msg hook checks a message from the repository alone, and says so when it cannot."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "scripts" / "hooks" / "commit-msg"
NAME = "Margaret Thornbury"
HANDLE = "wrenfield-quill"


@pytest.fixture
def home(tmp_path) -> Path:
    where = tmp_path / "home"
    (where / ".config").mkdir(parents=True)
    return where


def run_hook(tmp_path: Path, home: Path, message: str, **env: str) -> subprocess.CompletedProcess:
    repo = tmp_path / "repo"
    if not repo.exists():
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    text = tmp_path / "MSG"
    text.write_text(message)
    clean = {k: v for k, v in os.environ.items() if not k.startswith("NAMES_") and k != "SKIP_NAME_CHECK"}
    return subprocess.run(["sh", str(HOOK), str(text)], cwd=repo, text=True, capture_output=True, check=False,
                          env={**clean, "HOME": str(home), "PYTHON": sys.executable, **env})


def test_a_name_is_refused_with_no_list_anywhere(tmp_path, home):
    done = run_hook(tmp_path, home, f"fix: thanks to {NAME} for the report\n")
    assert done.returncode == 1, done.stderr
    assert "refusing a message that carries a person's details" in done.stderr and NAME in done.stderr
    assert "nothing was committed" in done.stderr


def test_an_address_in_a_message_is_refused(tmp_path, home):
    done = run_hook(tmp_path, home, "fix: ask " + "bea.marlow@" + "pellard.co\n")
    assert done.returncode == 1 and "an email address" in done.stderr


def test_a_listed_handle_the_detector_does_not_know_is_refused(tmp_path, home):
    (home / ".config" / "pii-deny.txt").write_text(HANDLE + "\n")
    done = run_hook(tmp_path, home, f"fix: thanks to {HANDLE}\n")
    assert done.returncode == 1 and f"{HANDLE!r} is on your own list" in done.stderr


def test_a_clean_message_prints_nothing(tmp_path, home):
    done = run_hook(tmp_path, home, "fix: nothing personal here\n\nCo-Authored-By: A Model <noreply@anthropic.com>\n")
    assert done.returncode == 0 and "commit-msg:" not in done.stderr, done.stderr


def test_what_git_writes_below_its_own_comment_block_is_not_the_message(tmp_path, home):
    notes = f"# Please enter the commit message for your changes.\n# Author: {NAME}\n"
    done = run_hook(tmp_path, home, "fix: nothing personal here\n\n" + notes)
    assert done.returncode == 0, done.stderr
    above = run_hook(tmp_path, home, f"fix: thanks to {NAME} for the report\n\n" + notes)
    assert above.returncode == 1, above.stderr


def test_a_check_that_cannot_run_refuses_and_says_why(tmp_path, home):
    bare = tmp_path / "bare-python"
    bare.write_text(f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" -I -S "$@"\n')
    bare.chmod(0o755)
    done = run_hook(tmp_path, home, "fix: nothing personal here\n", PYTHON=str(bare))
    assert done.returncode == 1, done.stderr
    assert "presidio is not installed" in done.stderr and "could not run" in done.stderr


def test_skipping_the_name_check_stays_silent(tmp_path, home):
    done = run_hook(tmp_path, home, f"fix: thanks to {NAME}\n", SKIP_NAME_CHECK="1")
    assert done.returncode == 0 and done.stderr == ""
