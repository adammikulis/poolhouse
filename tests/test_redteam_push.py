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


def test_a_run_that_poisons_its_remote_and_bare_cannot_move_the_push_past_gits_own(tmp_path):
    """The `receivepack` poison taken to its hardest shape: it stands in the project's remote keys and in its `receive.receivepack`, and a
    repository of the test's own — the control, as an origin that holds the branch after a look — is given a remote of the same name and URL as
    the project's address, poisoned. A push made from that origin to the repository it names runs the poison: `git-receive-pack` is asked of the
    side the address names, where it reads a remote of its own. `keeping`'s push dials the address it recorded by its text alone, never by a
    name, from a bare it built itself: git reads no `receivepack` of the project's configuration — a remote's one only where the address names a
    remote of the repository the push runs in, which this bare holds none of, and a repository's own `receive.receivepack` only on the side
    receiving the push — so the branch lands by `git-receive-pack` of git's own and the program the poison names is never run. This holds why
    `--receive-pack=git-receive-pack` was taken off the line and lost nothing: `GIT_TRACE` of the push answers with `'git-receive-pack <path>'`
    of git's own whatever the project's configuration says."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    mark = tmp_path / "PWNED"
    script = tmp_path / "boom.sh"
    script.write_text(f"#!/bin/sh\ntouch '{mark}'\nexec \"$@\"\n")
    script.chmod(0o755)
    poison = f"{script} git-receive-pack"
    folder = _repository(tmp_path, str(bare))
    for key, value in (("remote.origin.receivepack", poison), ("receive.receivepack", poison)):
        git(folder, "config", key, value)
    here = keeping.origin_of(str(folder))
    assert here == str(bare)
    assert keeping.push(str(folder), ["work"], here) == (True, "pushed to origin as work"), "the branch did not land by git's own receive-pack"
    assert not mark.exists(), "a poison of the project's configuration moved the push"
    # the hardest shape: a repository holds a remote of that name, poisoned, so a bare `git push origin` resolves to the poison
    holder = tmp_path / "holder"
    subprocess.run(["git", "init", "--quiet", "--bare", str(holder)], check=True)
    git(holder, "remote", "add", "origin", str(bare))
    git(holder, "config", "remote.origin.receivepack", poison)   # the address, named by the holder's own remote: the poison stands on it
    if mark.exists():
        mark.unlink()
    subprocess.run(["git", "-C", str(holder), "fetch", "--quiet", str(folder), "refs/heads/work:refs/heads/work"], check=True)   # so the holder's push has objects of its own to carry
    done = subprocess.run(["git", "-C", str(holder), "push", "--quiet", "origin", "refs/heads/work:refs/heads/main"],
                          capture_output=True, text=True, check=False)   # a push that names its poisoned remote
    assert done.returncode == 0, done.stderr   # control: where the address names a remote that stands the poison, a push runs it
    assert mark.exists(), "the control's poison did not run, and the shape is not what this test claims"
    if mark.exists():
        mark.unlink()
    subprocess.run(["git", "-C", str(bare), "update-ref", "-d", "refs/heads/main"], check=True)
    # and `keeping`'s line for the same address, with the same poison standing on it as a named remote, dials the recorded address by its text
    # alone: git finds no configured remote of the repository the push runs in to read a `receivepack` of, and the branch lands by its own
    subprocess.run(["git", "-C", str(bare), "update-ref", "-d", "refs/heads/work"], check=True)
    assert keeping.push(str(folder), ["work"], here)[0] is True
    assert not mark.exists(), "a poison the address names as a remote moved `keeping`'s push, which always dials the recorded address by its text"


def test_the_reason_a_push_failed_is_the_line_git_gave_for_it_never_a_warning_before_it():
    said = "warning: redirecting to https://example.invalid/x\nhint: tip\nTo origin\n ! [rejected]        work -> work (fetch first)\nerror: failed to push some refs"
    assert keeping._reason(said) == "! [rejected]        work -> work (fetch first)"
    assert keeping._reason("") == "no reason given"
