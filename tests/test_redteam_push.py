"""Attacks on the push of an ended run's branch: hostile folder and branch names reach git as one argument each, with no shell, and nothing is
forced or deleted. Real git and a bare repository on this computer; nothing here reaches a service."""

from __future__ import annotations

import subprocess

from cards_kit import committed, git

from poolhouse import keeping

FOLDER = "--exec-path; $(touch pwned) `touch pwned` & x"


def test_a_hostile_folder_and_hostile_branch_names_reach_the_push_as_one_argument_each(tmp_path):
    folder = tmp_path / FOLDER
    folder.mkdir()
    committed(folder)
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    git(folder, "remote", "add", "origin", str(bare))
    git(folder, "branch", "--quiet", "agent/$(touch${IFS}pwned)")
    said = keeping.push(str(folder), ["agent/$(touch${IFS}pwned)", "x; touch pwned", "`touch pwned`", "--force", "-d"])
    assert said.count("not pushed") == 4 and "pushed to origin as agent/$(touch${IFS}pwned)" in said, said
    assert not list(tmp_path.rglob("pwned")), "no word of a name was run"
    assert subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", "refs/heads/agent/$(touch${IFS}pwned)"], check=False,
                          capture_output=True).returncode == 0, "the branch itself arrived under its own name, as one argument"
    assert subprocess.run(["git", "-C", str(bare), "for-each-ref", "--format=%(refname)"], check=True, capture_output=True,
                          text=True).stdout.split() == ["refs/heads/agent/$(touch${IFS}pwned)"], "nothing else, and no force or deletion"
