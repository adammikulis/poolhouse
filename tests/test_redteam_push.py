"""Attacks on the push of an ended run's branch: hostile folder and branch names reach git as one argument each, with no shell, and nothing is
forced or deleted. Real git and a bare repository on this computer; nothing here reaches a service."""

from __future__ import annotations

import subprocess

from backlog_kit import committed, git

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
    pushed, said = keeping.push(str(folder), ["agent/$(touch${IFS}pwned)", "x; touch pwned", "`touch pwned`", "--force", "-d"], str(bare))
    assert not pushed and said.count("not pushed") == 4 and "pushed to origin as agent/$(touch${IFS}pwned)" in said, said
    assert not list(tmp_path.rglob("pwned")), "no word of a name was run"
    assert subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", "refs/heads/agent/$(touch${IFS}pwned)"], check=False,
                          capture_output=True).returncode == 0, "the branch itself arrived under its own name, as one argument"
    assert subprocess.run(["git", "-C", str(bare), "for-each-ref", "--format=%(refname)"], check=True, capture_output=True,
                          text=True).stdout.split() == ["refs/heads/agent/$(touch${IFS}pwned)"], "nothing else, and no force or deletion"


def _repository(tmp_path, url):
    """A project whose `origin` is ``url`` and whose branch `work` holds a commit; the folder."""
    folder = tmp_path / "project"
    folder.mkdir()
    committed(folder)
    git(folder, "branch", "work")
    git(folder, "remote", "add", "origin", url)
    return folder


def test_a_program_the_projects_configuration_names_is_never_run_by_a_push_or_a_look_at_origin(tmp_path):
    """Every worktree shares `.git/config`, which a run writes with the account's whole reach: the push reads it as text and starts none of what it names."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    mark = tmp_path / "PWNED"
    folder = _repository(tmp_path, str(bare))
    script = tmp_path / "boom.sh"
    script.write_text(f"#!/bin/sh\ntouch '{mark}'\nexec \"$@\"\n")
    script.chmod(0o755)
    for key, value in (("remote.origin.receivepack", f"{script} git-receive-pack"), ("remote.origin.uploadpack", f"{script} git-upload-pack"),
                       ("core.sshCommand", str(script)), ("core.askPass", str(script)), ("core.gitProxy", str(script)),
                       ("credential.helper", f"!{script} true"), ("credential.https://127.0.0.1:1/.helper", f"!{script} true")):
        git(folder, "config", key, value)
    here = keeping.origin_of(str(folder))
    assert here == str(bare), "read as text, before anything of the configuration is run"
    assert keeping.push(str(folder), ["work"], here) == (True, "pushed to origin as work")
    assert keeping.holds(str(folder), "work", here) and not keeping.holds(str(folder), "absent", here)
    assert not mark.exists(), "the program the receivepack key names ran"
    pushed, said = keeping.push(str(folder), ["work"], "ssh://127.0.0.1:1/nothing.git")   # the transport that reads core.sshCommand, nobody there
    assert not pushed and "not pushed to origin" in said and not mark.exists(), "the program core.sshCommand names ran"
    git(folder, "remote", "set-url", "origin", f"ext::{script} nothing")   # a transport that is a program: no address is taken from it
    assert keeping.origin_of(str(folder)) == ""
    assert keeping.push(str(folder), ["work"], f"ext::{script} nothing")[0] is False and not mark.exists()
    assert not keeping.holds(str(folder), "work", f"ext::{script} nothing") and not mark.exists()


def test_the_reason_a_push_failed_is_the_line_git_gave_for_it_never_a_warning_before_it():
    said = "warning: redirecting to https://example.invalid/x\nhint: tip\nTo origin\n ! [rejected]        work -> work (fetch first)\nerror: failed to push some refs"
    assert keeping._reason(said) == "! [rejected]        work -> work (fetch first)"
    assert keeping._reason("") == "no reason given"
