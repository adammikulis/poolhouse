"""Attacks on the processes the card runner and a landing start: hostile folder names, arguments, refs and bytes from a repository. Real git and
real child processes; nothing here reaches a service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from cards_kit import card, committed, git, project

import poolhouse
from poolhouse import (
    agent_task_store,
    agent_task_tree,
    cards,
    cards_keep,
    cards_land,
    cards_run,
    paths,
)

FOLDER = "--exec-path; $(touch pwned) `touch pwned` & x"
HOSTILE = ["--project", "a folder; touch pwned", "$(touch pwned)", "`touch pwned`", "& touch pwned", "-c",
           "open('pwned', 'w')", "two\nlines", "*", ""]


def test_a_hostile_source_checkout_folder_reaches_git_as_one_argument(tmp_path, monkeypatch):
    source = tmp_path / FOLDER
    source.mkdir()
    commit = committed(source)
    monkeypatch.setattr(paths, "source_checkout", lambda: source)
    monkeypatch.chdir(tmp_path)
    assert cards_keep.code() == f"source {commit}"
    assert not list(tmp_path.rglob("pwned"))


def test_a_runner_that_runs_itself_again_keeps_each_hostile_argument_as_it_was(tmp_path):
    script = tmp_path / "again.py"
    script.write_text("import json, os, sys\n"
                      "from poolhouse import cards_keep\n"
                      "before = os.environ.get('RAN_AS')\n"
                      "if not before:\n"
                      "    os.environ['RAN_AS'] = str(os.getpid())\n"
                      "    cards_keep.reexec()\n"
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
    code, said = cards_land.run([sys.executable, "-c", echo, *HOSTILE], folder)
    assert code == 0 and json.loads(said) == [HOSTILE, ""]
    assert not list(tmp_path.rglob("pwned"))
    code, said = cards_land.run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes([255, 254])); sys.exit(3)"], folder)
    assert code == 3 and said, "output that is no text is shown, not raised"
    code, said = cards_land.run([str(folder / "$(touch pwned)")], folder)
    assert code == 1 and said and not list(tmp_path.rglob("pwned"))


def test_a_hostile_folder_and_hostile_branch_names_reach_the_push_of_a_runs_branch_as_one_argument_each(tmp_path):
    folder = tmp_path / FOLDER
    folder.mkdir()
    committed(folder)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    git(folder, "remote", "add", "origin", str(bare))
    git(folder, "branch", "--quiet", "agent/$(touch${IFS}pwned)")
    rec = agent_task_store.AgentTask("agent-aaaaaa", "lead", "board", "task", str(folder), "m.gguf", source=str(folder), edit=True)
    said = agent_task_tree.pushed(rec, ["agent/$(touch${IFS}pwned)", "x; touch pwned", "`touch pwned`", "--force", "-d"])
    assert said.count("not pushed") == 4 and "pushed to origin as agent/$(touch${IFS}pwned)" in said, said
    assert not list(tmp_path.rglob("pwned")), "no word of a name was run"
    assert subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", "refs/heads/agent/$(touch${IFS}pwned)"], check=False,
                          capture_output=True).returncode == 0, "the branch itself arrived under its own name, as one argument"
    assert subprocess.run(["git", "-C", str(bare), "for-each-ref", "--format=%(refname)"], check=True, capture_output=True,
                          text=True).stdout.split() == ["refs/heads/agent/$(touch${IFS}pwned)"], "nothing else, and no force or deletion"


def _landed_card(tmp_path: Path, monkeypatch) -> tuple[Path, Path, cards.Card]:
    """A project in a hostile folder whose one card origin's development branch holds as it stands."""
    monkeypatch.setenv("POOLHOUSE_DEV_BRANCH", "dev")
    monkeypatch.chdir(tmp_path)
    root = project(tmp_path / FOLDER)
    path = card(root, "junk-card")
    git(root, "update-ref", "refs/remotes/origin/dev", committed(root))
    [found] = cards.load(root)[0]
    return root, path, found


def test_a_local_branch_or_tag_named_like_origins_does_not_pass_a_changed_card_as_landed(tmp_path, monkeypatch):
    root, path, found = _landed_card(tmp_path, monkeypatch)
    landed = cards_run.card_digest(root, found)
    assert cards_run.landed_as(root, found) == landed
    path.write_text(path.read_text(encoding="utf-8") + "# changed by someone who landed nothing\n", encoding="utf-8")
    forged = committed(root)
    git(root, "branch", "origin/dev", forged)
    git(root, "tag", "origin/dev", forged)
    assert cards_run.landed_as(root, found) == landed != cards_run.card_digest(root, found)
    assert not list(tmp_path.rglob("pwned"))


def test_a_card_whose_landed_bytes_are_not_utf8_is_not_taken_as_landed_and_raises_nothing(tmp_path, monkeypatch):
    root, path, found = _landed_card(tmp_path, monkeypatch)
    good = path.read_bytes()
    path.write_bytes(good + b"# \xff\xfe\n")
    git(root, "update-ref", "refs/remotes/origin/dev", committed(root))
    path.write_bytes(good)
    assert cards_run.landed_as(root, found) != cards_run.card_digest(root, found)
