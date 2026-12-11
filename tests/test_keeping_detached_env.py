"""A detached process's environment, as the card runner's is: no home of its own, and no other process's transport.

The runner of a finished card's branch is started by the host with no ``HOME`` — git reads its global configuration, where the account's
helpers stand, in that variable — and whatever another process left in ``GIT_SSH_COMMAND`` or ``GIT_PROXY_COMMAND`` reaches it too: git
reads those as the account's transport of every address it dials, and reads an empty one of them as the transport of none, which dials
nothing. Every git `keeping` runs is therefore started with the account's home put back and those variables taken out, its askpass
variables and the terminal a login shell names stood empty, and no protocol but the ones of here allowed. These tests hold `keeping._env`
and `keeping._account_home` — the environment every push of the runner's line is started with — on the environment of the process that
runs them, which `tests/conftest.py` already moved to a temporary directory: no credential of any account is read, named or given to
anything, and nothing is dialled."""

from __future__ import annotations

import os

from poolhouse import keeping


def test_an_environment_that_names_no_home_is_given_the_accounts(tmp_path, monkeypatch):
    """The detached runner's environment, and the home every git of here is started with: the environment names no home for git at all — no
    ``HOME``, no ``USERPROFILE`` — and what every git of here is given is the account's home as `poolhouse.home` names it, where the code before
    the fix started its gits with the environment as it was handed it, and a git of no home reads no global configuration of the account at
    all. The read of the account's places answers nothing of a git started so (`test_the_accounts_helper_for_the_host_is_read_from_the_accounts_home_alone`),
    and a push of an account whose configuration stands where a homeless git never looks carries no helper for any host
    (`test_an_environment_that_names_no_home_still_finds_the_accounts_helpers_for_a_push`)."""
    found = tmp_path / "account-home"
    found.mkdir()
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # `poolhouse.home`, which is all that is left, names this folder
    assert keeping._account_home() == str(found), "the account's home is what is left when the environment names none"
    assert keeping._env()["HOME"] == str(found), "and every git of here is started with it"


def test_the_home_an_environment_names_is_the_one_its_gits_read_the_accounts_places_from(tmp_path, monkeypatch):
    """What the process was started with is what git would have read, so it is what is given back: the environment's ``HOME`` answers for the
    account, then ``USERPROFILE`` — what git for Windows reads where there is no ``HOME`` — and `poolhouse.home` is asked only when the
    environment names neither."""
    named = tmp_path / "named"
    other = tmp_path / "other"
    for folder in (named, other):
        folder.mkdir()
    for each in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(each, str(named))
    monkeypatch.setattr(keeping.home, "user_home", lambda: other)   # what `poolhouse.home` would say while the environment names a home, which git never read
    assert keeping._account_home() == str(named), "the environment's home answers for the account"
    monkeypatch.delenv("HOME", raising=False)
    assert keeping._account_home() == str(named), "and the variable git for Windows reads answers for an account with no `HOME`"
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert keeping._account_home() == str(other), "what is left is the home `poolhouse.home` names"


def test_a_detached_process_handed_an_environment_keeps_it_from_the_git_it_runs(tmp_path, monkeypatch):
    """What another process wrote into the environment reaches none of the git `keeping` runs: `GIT_SSH_COMMAND` and `GIT_PROXY_COMMAND` —
    which git reads as the account's transport of every address it dials, and which it reads an empty one of as the transport of none, that
    dials nothing — are taken out of what it starts git with altogether, no askpass of the environment is left standing to be asked, and no
    file of the account's places is named by path, while the account's home stands there. The card runner is such a process."""
    named = tmp_path / "account-home"
    named.mkdir()
    monkeypatch.setenv("HOME", str(named))
    for each, answer in (("GIT_SSH_COMMAND", "ssh -i /other/process/key"), ("GIT_ASKPASS", "/other/process/ask.sh"),
                         ("SSH_ASKPASS", "/other/process/ask.sh"), ("SSH_ASKPASS_COMMAND", "/other/process/ask.sh"),
                         ("SSH_ASKPASS_REQUIRE", "always"), ("SSH_TTY", "/dev/ttys000"),
                         ("GIT_PROXY_COMMAND", "/other/process/proxy"), ("GIT_CONFIG_GLOBAL", "/other/process/gitconfig"),
                         ("GIT_CONFIG_SYSTEM", "/other/process/gitconfig-system")):
        monkeypatch.setenv(each, answer)
    made = keeping._env()
    assert "GIT_SSH_COMMAND" not in made, "a transport another process named is not the account's transport, and none is named for it either"
    assert "GIT_PROXY_COMMAND" not in made, "no proxy of the environment stands between a push and its address"
    assert "GIT_CONFIG_GLOBAL" not in made and "GIT_CONFIG_SYSTEM" not in made, \
        "no file of the account's places is named by path: git finds them where the home stands"
    assert (made["GIT_ASKPASS"] == made["SSH_ASKPASS"] == made["SSH_ASKPASS_COMMAND"]
            == made["SSH_ASKPASS_REQUIRE"] == made["SSH_TTY"] == ""), "and nothing handed over answers for the account either"
    assert made["HOME"] == str(named), "the account's home stands there, whatever the process was started with"
    assert made["GIT_TERMINAL_PROMPT"] == "0", "and git is asked nothing of its own accord"
    assert made["GIT_ALLOW_PROTOCOL"] == keeping.PROTOCOLS, "and no transport but the ones of here is dialled"


def test_no_git_of_here_is_asked_or_dials_a_transport_none_of_the_account_named(tmp_path, monkeypatch):
    """The same in the git itself: `network` starts it with that environment, so a process that was handed an `ssh` to dial, an askpass to be
    asked with, and the path of a configuration file to read stands none of them before git — what it prints back is git's own answer of an
    origin that does not answer, and neither the program another process named nor the file it pointed the way to is reached."""
    named = tmp_path / "account-home"
    named.mkdir()
    dialled = tmp_path / "HANDED-SSH-RAN"
    handed = tmp_path / "handed-over-ssh.sh"
    handed.write_text("#!/bin/sh\ntouch '{dialled}'\nexit 255\n".replace("{dialled}", str(dialled)), encoding="utf-8")
    handed.chmod(0o755)
    elsewhere = tmp_path / "the-file-another-process-named"   # a global configuration the environment was handed the path of, which is no place the account wrote a line
    elsewhere.write_text('[credential "https://named-in-a-test.invalid"]\n\thelper = /the/file-of-another-process\n[credential]\n\thelper = /the/file-of-another-process\n', encoding="utf-8")
    for each in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(each, str(named))
    monkeypatch.setenv("GIT_SSH_COMMAND", str(handed))   # what a process that is not the account left standing
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(elsewhere))   # and the path of a configuration file it pointed the way to: git reads a file named by the environment as a scope of the machine, which is no place of the account's
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    code, printed = keeping.network(str(tmp_path), "ls-remote", "ssh://git@nowhere-of-the-test.invalid/x.git", seconds=8)
    assert code, f"an origin of no account's dialled: {printed}"
    assert not dialled.exists(), f"the transport another process named was dialled: {printed}"
    assert keeping._account_home() == str(named), "and the account's places are read where its home stands"
    assert keeping._account_config("credential.helper") == [], \
        f"the file another process named by path stands among the account's places: {keeping._account_config('credential.helper')!r}"
