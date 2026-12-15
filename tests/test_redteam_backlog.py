"""Attacks on the processes the backlog runner and a landing start: hostile folder names, arguments, refs and bytes from a repository. Real git and
real child processes; nothing here reaches a service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from backlog_kit import committed, git, project, spec

import poolhouse
from poolhouse import backlog, backlog_keep, backlog_land, backlog_run, paths

FOLDER = "--exec-path; $(touch pwned) `touch pwned` & x"
HOSTILE = ["--project", "a folder; touch pwned", "$(touch pwned)", "`touch pwned`", "& touch pwned", "-c",
           "open('pwned', 'w')", "two\nlines", "*", ""]


def test_a_hostile_source_checkout_folder_reaches_git_as_one_argument(tmp_path, monkeypatch):
    source = tmp_path / FOLDER
    source.mkdir()
    commit = committed(source)
    monkeypatch.setattr(paths, "source_checkout", lambda: source)
    monkeypatch.chdir(tmp_path)
    assert backlog_keep.code() == f"source {commit}"
    assert not list(tmp_path.rglob("pwned"))


def test_a_runner_that_runs_itself_again_keeps_each_hostile_argument_as_it_was(tmp_path):
    script = tmp_path / "again.py"
    script.write_text("import json, os, sys\n"
                      "from poolhouse import backlog_keep\n"
                      "before = os.environ.get('RAN_AS')\n"
                      "if not before:\n"
                      "    os.environ['RAN_AS'] = str(os.getpid())\n"
                      "    backlog_keep.reexec()\n"
                      "print(json.dumps([sys.argv[1:], before == str(os.getpid())]))\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path(poolhouse.__file__).resolve().parent.parent)}
    done = subprocess.run([sys.executable, str(script), *HOSTILE], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60,
                          check=True)
    assert json.loads(done.stdout) == [HOSTILE, True]
    assert not (tmp_path / "pwned").exists()


def test_hostile_words_of_a_landing_command_each_arrive_as_one_argument_with_no_input_to_read(tmp_path):
    folder = tmp_path / FOLDER
    folder.mkdir()
    echo = "import json, sys; print(json.dumps([sys.argv[1:], sys.stdin.read()]))"
    code, said = backlog_land.run([sys.executable, "-c", echo, *HOSTILE], folder)
    assert code == 0 and json.loads(said) == [HOSTILE, ""]
    assert not list(tmp_path.rglob("pwned"))
    code, said = backlog_land.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes([255, 254])); sys.exit(3)"], folder)
    assert code == 3 and said, "output that is no text is shown, not raised"
    code, said = backlog_land.run([str(folder / "$(touch pwned)")], folder)
    assert code == 1 and said and not list(tmp_path.rglob("pwned"))


def _landed_spec(tmp_path: Path, monkeypatch) -> tuple[Path, Path, backlog.Spec]:
    """A project in a hostile folder whose one job origin's development branch holds as it stands."""
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    monkeypatch.chdir(tmp_path)
    root = project(tmp_path / FOLDER)
    path = spec(root, "junk-job")
    git(root, "update-ref", "refs/remotes/origin/dev", committed(root))
    [found] = backlog.load(root)[0]
    return root, path, found


def test_a_local_branch_or_tag_named_like_origins_does_not_pass_a_changed_job_as_landed(tmp_path, monkeypatch):
    root, path, found = _landed_spec(tmp_path, monkeypatch)
    landed = backlog_run.spec_digest(root, found)
    assert backlog_run.landed_as(root, found) == landed
    path.write_text(path.read_text(encoding="utf-8") + "# changed by someone who landed nothing\n", encoding="utf-8")
    forged = committed(root)
    git(root, "branch", "origin/dev", forged)
    git(root, "tag", "origin/dev", forged)
    assert backlog_run.landed_as(root, found) == landed != backlog_run.spec_digest(root, found)
    assert not list(tmp_path.rglob("pwned"))


def test_a_job_whose_landed_bytes_are_not_utf8_is_not_taken_as_landed_and_raises_nothing(tmp_path, monkeypatch):
    root, path, found = _landed_spec(tmp_path, monkeypatch)
    good = path.read_bytes()
    path.write_bytes(good + b"# \xff\xfe\n")
    git(root, "update-ref", "refs/remotes/origin/dev", committed(root))
    path.write_bytes(good)
    assert backlog_run.landed_as(root, found) != backlog_run.spec_digest(root, found)
