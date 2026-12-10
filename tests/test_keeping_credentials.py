"""The push of an ended run's branch signs in as the account signs in.

Two things kept the card runner from pushing a finished card's branch, both about where its git looks for the account's authentication:

1. It looked in the wrong place. A detached process the host starts has no ``HOME`` in its environment, and git finds the account's global
   configuration under ``HOME``, so every read found nothing: the push carried no credential helper at all, and with `GIT_TERMINAL_PROMPT=0`
   it ended as the runner's log repeated: `fatal: could not read Username for 'https://github.com': terminal prompts disabled`, while
   `git push` from the account's own shell, whose environment has its home, went through with the helper the account set there.
   (`keeping._account_home` puts the home back for every git of here, and the account's places are read from outside every repository.)
2. It read too few keys. A person's working authentication for one host commonly stands in the URL-scoped key
   (`credential.https://github.com.helper`, as the `gh` CLI writes it) while the bare `credential.helper` there is empty. A push that carried
   only the bare key's values reached the host with no helper. (`keeping._helpers` carries every helper key the account names, each reset
   before its own values are put back, for the host the address dials and for every other the account set one under.)

A push over ssh dials the account's own ssh, read from the account's places (`core.sshCommand`) and, standing last, from the account's
environment (`transport_options`), which the runner that pushes its branches hands over; it is never read from the configuration of the
repository being pushed or of a worktree of it, which a run could have written — `--no-local` reaches none of that from inside a worktree, and
so is not asked.

`keeping` still never runs what the project's configuration names: each key is reset and only the account's values put back, and the account's
places are read of the account's global configuration alone.

PLUMBING ONLY: no network is reached. The helper is a program of the test that answers a decoy and holds no credential, and every origin is a
bare repository on this computer or an address of a host that is never dialled. The settings a push signs in with are read as they leave
`keeping.network`, which still runs git. Some tests push for real to a bare repository here — over a local path, and over ssh with a program of
the test standing in for the transport, which runs the receive-pack it is given on a repository here — so the branch lands on origin, and
nothing outside this machine was ever reached. Real git, temporary repositories and a temporary HOME only.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from cards_kit import committed, git

from poolhouse import keeping

HOSTED = "github.com"   # the host of the card runner's log, named in an address but never dialled: its push cannot get past the address's owner
SCOPED = f"credential.https://{HOSTED}.helper"   # the key git matches for `HOSTED`, as `gh auth` writes it
HOST = "localhost"   # the machine one push of this file dials for real, over a transport of the test's standing in for ssh
SSHED = f"ssh://{HOST}"   # the host of that address, as a URL of it stands: the host git dials and names a helper under
LOCAL = f"credential.{SSHED}.helper"   # and the key git matches for a push to this machine, as for any other host


def _account(folder: Path, scoped: str, bare: str, other: str = "") -> Path:
    """A temporary HOME whose global git configuration holds the account's helpers as ``scoped`` and ``bare`` (words git runs as a helper),
    each in its key: the scoped one under `[credential "https://github.com"]`, as `gh auth` writes it, and ``other`` under a second host's
    key (`[credential "ssh://localhost"]`, the host an ssh push of this file dials). An empty ``bare`` leaves that key set and empty, which is
    what the machine that runs the card runner looks like."""
    (folder / ".config").mkdir(parents=True, exist_ok=True)
    keys = ["[credential]", "\thelper =", "", f'[credential "https://{HOSTED}"]', f"\thelper = {scoped}"]   # one section each, as `gh auth` writes them
    if other:
        keys += ["", f'[credential "{SSHED}"]', f"\thelper = {other}"]
    if bare:
        keys[1] = f"\thelper = {bare}"
    (folder / ".gitconfig").write_text("\n".join(keys) + "\n", encoding="utf-8")   # every line stands on its own
    return folder


def _helper(path: Path, *lines: str) -> Path:
    """A program of the test that runs ``lines``: what a hostile one is asked to mark, and a decoy answer. It holds no credential."""
    path.write_text("#!/bin/sh\n" + "".join(f"{each}\n" for each in lines), encoding="utf-8")
    path.chmod(0o755)
    return path


def _asked(tmp_path, name: str, *when: str) -> tuple[Path, Path]:
    """The account's own helper, as a program that touches ``name`` when git asks it and answers with a decoy. (Its path, the marker.)
    ``when`` are more lines it runs, for a helper that stands in for the transport too: an ssh push runs what it is given as its ssh, and the
    decoy it answers is what that transport signs in with."""
    asked = tmp_path / f"ASKED-{name}"
    return _helper(tmp_path / f"account-{name}.sh", f"touch '{asked}'", *when,
                   "echo username=plumbing", "echo password=not-a-secret"), asked


def _project(tmp_path, folder_name: str, *, origin: Path | None = None) -> tuple[Path, Path, Path]:
    """A toy project named ``folder_name`` (a run of these shares one folder) with a branch `work` and a bare origin of its own (``origin``
    where one is wanted in advance). Both helper keys of its own configuration name a program a push must never run (its ``boom``), and it
    rewrites every address of ``HOSTED`` to one of its own naming. (The folder, the origin, the marker the poison leaves.)"""
    folder = tmp_path / folder_name
    folder.mkdir()
    committed(folder)
    git(folder, "branch", "work")
    origin = tmp_path / "origin.git" if origin is None else origin
    origin.parent.mkdir(parents=True, exist_ok=True)   # the origin may stand somewhere of its own
    subprocess.run(["git", "init", "--quiet", "--bare", str(origin)], check=True)
    git(folder, "remote", "add", "origin", str(origin))
    ran = tmp_path / f"PROJECT-HELPER-RAN-{folder_name}"
    poison = _helper(tmp_path / f"boom-{folder_name}.sh", f"touch '{ran}'",
                     "echo username=from-the-project", "echo password=not-a-secret")
    git(folder, "config", "credential.helper", f"!{poison}")
    git(folder, "config", SCOPED, f"!{poison}")
    git(folder, "config", "url.git@evil.test:.insteadOf", f"https://{HOSTED}/")   # no address of this file begins with `HOSTED`, so it rewrites none of them
    return folder, origin, ran


@pytest.fixture
def account(tmp_path, monkeypatch):
    """Move the account's places to a temporary HOME the test writes; ``account`` writes its global git configuration there. Nothing of the
    real account's home is read, and no credential of it is given to git: every way git and `keeping` find the account's home — ``HOME``,
    ``USERPROFILE``, `poolhouse.home` — is pointed at this file's folder, so what a push carries can only be what this file wrote."""
    def set_up(scoped: str, bare: str, other: str = "", *, home: str = "home") -> Path:
        folder = _account(tmp_path / home, scoped, bare, other=other)
        for each in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(each, str(folder))
        for each, value in (("GIT_CONFIG_GLOBAL", str(folder / ".gitconfig")), ("GIT_CONFIG_SYSTEM", os.devnull),
                            ("GIT_CONFIG_NOSYSTEM", "1"), ("POOLHOUSE_HOME", str(folder / ".poolhouse"))):   # the places git and `poolhouse.home` find: this file's folder, never the real account's
            monkeypatch.setenv(each, value)
        monkeypatch.setattr(keeping.home, "user_home", lambda: folder)   # and the home `keeping` falls back to is this file's folder
        for each in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_CONFIG_COUNT", "GIT_CONFIG"):   # no other way for anything but this file to name git a setting
            monkeypatch.delenv(each, raising=False)
        return folder

    return set_up


@pytest.fixture
def carried(monkeypatch):
    """What the push, the look at origin and the fetch are given to sign in with: the `-c` settings each carries. ``carried`` records them as
    they leave `keeping.network`, which still runs git."""
    seen: list[tuple[str, tuple[str, ...]]] = []
    real = keeping.network

    def asked(where, *words, options=(), seconds=None):
        if words and words[0] in {"push", "ls-remote", "fetch"}:
            seen.append((words[0], tuple(options)))
        return real(where, *words, options=options, seconds=seconds)

    monkeypatch.setattr(keeping, "network", asked)
    return seen


def credentials(options: tuple[str, ...]) -> list[str]:
    """The credential settings among what a push is given: the helper keys, each reset and put back in order."""
    return [each for each in options if each.startswith("credential.") and not each.startswith("credential.interactive")]


def test_a_push_to_the_host_the_account_names_its_helper_under_carries_that_helper(tmp_path, account, carried):
    """The machine as it is: the account's working authentication is the scoped key of its global configuration and the bare key there is
    empty, while the project's configuration poisons both keys with a program that must never run."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(str(scoped), "")
    folder, _origin, _ran = _project(tmp_path, "carried-one")
    assert keeping.push(str(folder), ["work"], f"https://{HOSTED}/nothing.git")[0] is False   # never reached: the settings are what is asked
    [(_command, options)] = carried
    assert f"{SCOPED}={scoped}" in options, f"the push carried no helper for the host the account named one under: {options}"
    assert "credential.helper=" in options, "the bare key is reset, so no helper from anywhere the account did not name survives"
    assert not any("boom" in each for each in options), f"the project's helper is put on the command line: {options}"
    assert not any(each.startswith("-C") or "evil.test" in each for each in options), "no address of the project's configuration is put on the command line"


def test_the_helpers_a_push_carries_are_the_accounts_for_the_host_alone(tmp_path, account, carried):
    """The keys a push is given are the account's bare helper and the one key of the address's host, each reset and put back with the values
    the account stands there, and the host's own key standing last so its helper answers for the address it dials: the account's helper for
    another host is not read and not carried, though it stands in the account's global configuration, and an `insteadOf` of the project's
    configuration rewrites no address that is asked for here."""
    scoped, other, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret")
                           for each in ("scoped", "other", "bare"))
    account(str(scoped), str(bare), other=str(other))
    folder, _origin, _ran = _project(tmp_path, "carried-two")
    assert keeping.push(str(folder), ["work"], f"https://{HOSTED}/nothing.git")[0] is False
    [(_command, options)] = carried
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}", f"{SCOPED}=", f"{SCOPED}={scoped}"], \
        f"only the account's own keys for this host, the host's standing last, each reset and put back as it stands there: {credentials(options)}"


def test_a_local_path_and_an_unnamed_host_sign_in_with_the_accounts_bare_helper_only(tmp_path, account, carried):
    """An address of a repository here needs no helper for any host, and a host the account names none under takes the account's bare helper
    alone too, reset of everything else. (The key of the host an ssh address dials is carried after it, reset, because a push to a host is the
    one thing that decides which of the account's helpers signs it in: see the test above, and the one that stands the host's key last.)"""
    bare = _helper(tmp_path / "account-bare.sh", "echo username=plumbing", "echo password=not-a-secret")
    _scoped = _helper(tmp_path / "account-scoped.sh", "echo username=plumbing", "echo password=not-a-secret")
    account(str(_scoped), str(bare))
    folder, origin, _ran = _project(tmp_path, "local-and-unnamed")
    assert keeping.push(str(folder), ["work"], str(origin))[0]
    assert keeping.push(str(folder), ["work"], f"ssh://git@{HOSTED}/nothing.git")[0] is False
    for command, options in carried:
        keys = list(dict.fromkeys(each.split("=", 1)[0] for each in credentials(options)))
        assert keys == ["credential.helper"] or \
            keys == ["credential.helper", f"credential.ssh://{HOSTED}.helper"], \
            f"a push takes its keys from the account and the host it is named for, the bare one first, not from anywhere else ({command}): {keys}"


def test_a_look_at_origin_and_a_fetch_ask_signed_in_the_same_way_as_the_push(tmp_path, account, carried):
    """`holds` and `fetch` carry the account's helpers for the address, as `push` does: the look at origin and the fetch of a branch are
    asked to sign in exactly as the push is, the same key of the same host reset and put back with the account's own helper."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(str(scoped), "")
    folder, _origin, _ran = _project(tmp_path, "look-and-fetch")
    assert not keeping.holds(str(folder), "work", f"https://{HOSTED}/nothing.git")   # never reached: what the look is asked to sign in with is what is asked
    came, why = keeping.fetch(str(folder), "absent", f"https://{HOSTED}/nothing.git")
    assert not came, why
    assert [each[0] for each in carried] == ["ls-remote", "fetch"], "a look asks once, and a fetch once"
    for command, options in carried:
        assert f"{SCOPED}={scoped}" in options, f"{command} does not sign in with the account's helper for the address"


def test_a_push_to_the_host_the_account_names_no_helper_under_is_asked_nothing(tmp_path, account):
    """A push that has no way to sign in stays unasked and unanswered: the account names no helper for the host, the project names one but
    must not run, and what the push ends as is the card runner's own words."""
    _scoped, marked = _asked(tmp_path, "scoped")   # the account's helper stands under `HOSTED`, which this address does not name
    account(str(_scoped), "")
    folder, _origin, ran = _project(tmp_path, "asked-nothing")
    every, said = keeping.push(str(folder), ["work"], "ssh://git@nowhere.test/nothing.git", seconds=10)
    assert not every and "not pushed to origin" in said, said
    assert not marked.exists(), "no helper of the account is asked for a host it names none under"
    assert not ran.exists(), "and nothing of the project's configuration runs"


def test_a_push_over_ssh_carries_the_accounts_helpers_and_dials_the_ssh_its_environment_names(tmp_path, monkeypatch, carried):
    """The end to end, as the card runner's machine has it: a push of a finished run's branch to an ssh origin of this machine's own — the
    transport is a program of the test standing in for `ssh`, named as the account's `GIT_SSH_COMMAND`, which runs the receive-pack it is
    given on a bare repository here — made by a detached process that was given no ``HOME``, no ``USERPROFILE`` and nothing else git reads of
    the account's places. The account's home is found the way `poolhouse.home` names it when the environment has none, git is started with it,
    and the helper the account holds there is what the push is given to sign in with. The branch lands on origin, and nothing outside this
    machine was reached."""
    transport = _helper(tmp_path / "transport.sh", "echo dialed >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                        "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))   # what stands in for ssh: it runs the origin's program on the repository here, as the far side would
    helper, _marked = _asked(tmp_path, "ssh")   # the account's helper, standing in the bare key as the working authentication does on the
    found = _account(tmp_path / "runner", "", str(helper))   # runner's machine, and no scoped key set for anything
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # a detached process: the account's home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # `poolhouse.home`, which is all that is left, names this folder
    monkeypatch.setenv("GIT_SSH_COMMAND", str(transport))   # the ssh of the account, as its environment names it
    folder, origin, ran = _project(tmp_path, "ssh-end")
    assert origin.name == "origin.git", _project.__doc__   # the transport runs the receive-pack of this very repository
    every, said = keeping.push(str(folder), ["work"], f"ssh://localhost{origin}", seconds=20,   # as the runner that pushes its branches asks
                               options=keeping.transport_options(f"ssh://localhost{origin}"))
    assert every, said
    assert (tmp_path / "DIALED").exists(), "the push dialled the ssh the account names in its environment"
    assert f"credential.helper={helper}" in credentials(carried[0][1]), f"a detached runner pushes with no helper: {carried}"
    assert "credential.helper=" in credentials(carried[0][1]), "and the key stands reset before the account's own value is put back"
    assert not ran.exists(), "nothing of the project's configuration ran"
    assert origin_at(origin, "work") == git(folder, "rev-parse", "work"), "the branch is on origin"


def test_a_push_carries_the_accounts_own_ssh_alone_and_lands_the_branch_on_an_ssh_origin(tmp_path, monkeypatch, carried):
    """Where the ssh a push dials is named, as the settings that leave `keeping.network` say: the account's own — its `core.sshCommand` and the
    ssh its environment names, that one put after this so it answers for both — and never a program the configuration of the repository being
    pushed names, which a run could write. Both kinds of origin are reached over them for real: the account's ssh stands for the transport of
    an ssh origin of this machine, and a repository here needs no transport at all."""
    account_named = _helper(tmp_path / "account-config.sh", "echo config >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                            "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))
    env_named = _helper(tmp_path / "account-env.sh", "echo environment >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                        "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))
    poison = _helper(tmp_path / "repository-config.sh", f"touch '{tmp_path / 'REPOSITORY-RAN'}'", "exit 255")   # what a run writes as its ssh
    found = _account(tmp_path / "both", "", "")   # the account's home, whose bare helper key stands set and empty, as `gh auth` leaves it
    (found / ".gitconfig").write_text((found / ".gitconfig").read_text(encoding="utf-8") + f"\n[core]\n\tsshCommand = {account_named}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(found / ".gitconfig"))   # where the one git that reads the account's places finds them
    monkeypatch.setenv("GIT_SSH_COMMAND", str(env_named))
    folder, origin, ran = _project(tmp_path, "ssh-order")
    git(folder, "config", "core.sshCommand", str(poison))   # the shared configuration, as a run could have written it
    assert origin.name == "origin.git"
    every, said = keeping.push(str(folder), ["work"], f"ssh://localhost{origin}", seconds=20,   # as the runner that pushes its branches asks
                               options=keeping.transport_options(f"ssh://localhost{origin}"))
    assert every, said
    assert (tmp_path / "DIALED").exists(), "the push dialled the account's ssh, not one another configuration named"
    assert "environment" in (tmp_path / "DIALED").read_text(encoding="utf-8"), "and the environment of the account answers for it"
    assert not (tmp_path / "REPOSITORY-RAN").exists(), "no program of the repository's configuration ran"
    assert not ran.exists(), "nor any helper of it"
    _command, options = carried[0]
    assert f"core.sshCommand={account_named}" in options, f"the ssh of the account's configuration is not carried: {options}"
    assert not any(each == f"core.sshCommand={poison}" for each in options), f"a program of the repository's configuration is put on the line: {options}"
    assert origin_at(origin, "work") == git(folder, "rev-parse", "work"), "the branch is on origin"
    every, said = keeping.push(str(folder), ["work"], str(origin))   # a repository here, on no transport at all
    assert every, said


def test_a_push_dials_the_ssh_the_account_names_only_in_its_configuration(tmp_path, monkeypatch, carried):
    """The account names its ssh in its global configuration and nowhere in its environment: a push dials that program, on no ssh a repository's
    configuration could have named, and the branch lands on origin over it."""
    account_named = _helper(tmp_path / "account-only-config.sh", "echo config >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                            "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))
    poison = _helper(tmp_path / "repository-config.sh", f"touch '{tmp_path / 'REPOSITORY-RAN'}'", "exit 255")
    found = _account(tmp_path / "config-only", "", "")
    (found / ".gitconfig").write_text((found / ".gitconfig").read_text(encoding="utf-8") + f"\n[core]\n\tsshCommand = {account_named}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(found / ".gitconfig"))   # where the one git that reads the account's places finds them
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)   # the account names its ssh in one place only
    folder, origin, _ran = _project(tmp_path, "ssh-config-only")
    git(folder, "config", "core.sshCommand", str(poison))
    every, said = keeping.push(str(folder), ["work"], f"ssh://localhost{origin}", seconds=20)
    assert every, said
    assert (tmp_path / "DIALED").exists(), "the ssh of the account's configuration is the one dialled"
    assert not (tmp_path / "REPOSITORY-RAN").exists(), "and no program of the repository's configuration ran"
    assert f"core.sshCommand={account_named}" in carried[0][1], f"the account's own ssh is not among what the push carries: {carried[0][1]}"
    assert not any(each.startswith("core.sshCommand=") and each != f"core.sshCommand={account_named}" for each in carried[0][1]), \
        f"the account's ssh answers for the transport alone, with nothing but its own name before it: {carried[0][1]}"
    assert origin_at(origin, "work") == git(folder, "rev-parse", "work"), "the branch is on origin"


def test_the_helpers_a_push_carries_are_the_accounts_and_none_a_run_wrote(tmp_path, monkeypatch, carried):
    """What a push is given to sign in with is what stands in the account's places — the bare key and the one key of the host the address dials,
    each reset before its values are put back — and never a helper a run wrote into the project's own configuration, under either of those
    keys. (A push is made from a bare repository of nothing beside the account's, so what git reads there is the account's and nothing a run
    could have written; a worktree of a project is no place a push reads a helper from, which is why the read is never asked of the repository
    being pushed at all.)"""
    scoped, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret") for each in ("scoped", "bare"))
    found = _account(tmp_path / "account-alone", str(scoped), str(bare))
    for each in ("HOME", "USERPROFILE"):   # git finds the account's places the way `keeping` gives them: the home, no `GIT_CONFIG_GLOBAL`
        monkeypatch.setenv(each, str(found))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("GIT_CONFIG_SYSTEM", raising=False)   # read through git's own places, which hold this file's account alone
    folder, origin, ran = _project(tmp_path, "account-alone-project")
    assert keeping.push(str(folder), ["work"], str(origin))[0], "a branch reaches an origin here, signed in as the account"
    _command, options = carried[0]
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}"], \
        f"what a push is given to sign in with is the account's own, each key reset first: {credentials(options)}"
    assert not ran.exists(), "and nothing the project's configuration named ran"


def test_a_push_carries_the_accounts_helper_where_the_account_set_it_for_one_host_only(tmp_path, monkeypatch, carried):
    """A helper the account set for one host and no other (`credential.<scheme>://<host>.helper`, the key `gh auth` writes) is what signs a
    push to that host in, and the bare key of the account's configuration — the place a person's authentication for every host stands — is
    what a push to a repository here is given. Both are read from the account's places and from nowhere a run could have written them."""
    scoped, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret") for each in ("scoped", "bare"))
    found = _account(tmp_path / "one-host", str(scoped), str(bare))
    for each in ("HOME", "USERPROFILE"):   # git finds the account's places the way `keeping` gives them: the home, no `GIT_CONFIG_GLOBAL`
        monkeypatch.setenv(each, str(found))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("GIT_CONFIG_SYSTEM", raising=False)   # read through git's own places, which hold this file's account alone
    folder, origin, ran = _project(tmp_path, "one-host-project")
    assert keeping.push(str(folder), ["work"], str(origin))[0], "a branch reaches an origin here, signed in as the account"
    assert credentials(carried[0][1]) == ["credential.helper=", f"credential.helper={bare}"], \
        f"a push to a repository here takes no helper of any host but the account's bare one: {credentials(carried[0][1])}"
    assert keeping.push(str(folder), ["work"], f"https://{HOSTED}/gone.git", seconds=20)[0] is False   # the host is never dialled
    _command, options = carried[1]
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}", f"{SCOPED}=", f"{SCOPED}={scoped}"], \
        f"a push to a host takes the account's bare key and, standing last for git to answer with, the account's key for that host: {credentials(options)}"
    assert not ran.exists(), "and nothing the project's configuration named ran"


@pytest.mark.parametrize("address", ("git@nowhere.invalid:a/b.git", "ssh://git@nowhere.invalid/a/b.git"))   # both spellings dial ssh
def test_nothing_a_repository_configuration_names_dials_an_ssh_push(tmp_path, monkeypatch, address):
    """An account that names no ssh anywhere dials plain `ssh` and nothing else, in either spelling of an ssh address (`user@host:path` reads
    as ssh, and a program named as the ssh of a repository a run could have written is run by no other transport): the push ends as the
    address not answering, and the program never runs."""
    dialled = tmp_path / "REPOSITORY-SSH-RAN"
    poison = _helper(tmp_path / "repository-ssh.sh", f"touch '{dialled}'", "exit 255")
    _account(tmp_path / "plain", "", "")   # an account that names no ssh in either of its places
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    folder, _origin, ran = _project(tmp_path, "ssh-plain")
    git(folder, "config", "core.sshCommand", str(poison))
    every, said = keeping.push(str(folder), ["work"], address, seconds=20)
    assert not every, said
    assert not dialled.exists(), f"the program the repository's configuration named dialled: {said}"
    assert not ran.exists(), "and nothing of the project's configuration ran as a helper either"


def test_an_environment_that_names_no_home_still_finds_the_accounts_helpers_for_a_push(tmp_path, monkeypatch, carried):
    """The whole bug in one push: the account's helper stands in its global configuration under the host of the address, the detached runner's
    environment names no home for git to find that configuration in, and what the push is given to sign in with is that helper — where the
    code before the fix carried none, and the branch stayed home."""
    scoped, _marked = _asked(tmp_path, "scoped")   # the account's working authentication, as `gh auth` writes it: the host's key only
    found = _account(tmp_path / "detached", str(scoped), "")
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # the account's home, as `poolhouse.home` names it
    folder, _origin, ran = _project(tmp_path, "detached-push")
    assert keeping.push(str(folder), ["work"], f"https://{HOSTED}/nothing.git")[0] is False   # the host is never dialled
    _command, options = carried[0]
    assert f"{SCOPED}={scoped}" in credentials(options), \
        f"a detached runner carries no helper for the host the account named one under: {credentials(options)}"
    assert not ran.exists(), "nothing of the project's configuration ran instead"


def test_the_home_an_environment_names_is_the_one_git_reads_the_accounts_configuration_from(tmp_path, monkeypatch):
    """What the process was started with is what git would have read, so it is what is given back: the environment's ``HOME`` answers for the
    account, and `poolhouse.home` is asked only when the environment names none (`_account_home`)."""
    named = _account(tmp_path / "named", "named-host-scoped.sh", "")
    other = tmp_path / "other-home"
    other.mkdir()
    monkeypatch.setenv("HOME", str(named))
    monkeypatch.setattr(keeping.home, "user_home", lambda: other)   # what `poolhouse.home` would say, which git never read
    assert keeping._env()["HOME"] == str(named), "an environment with a home is left the home it has"
    code, answer = keeping.network(".", "config", "--global", "--get", SCOPED)
    assert not code and answer == "named-host-scoped.sh", f"the configuration of the home the environment named is what git read: {code} {answer!r}"
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(named))   # what git for Windows reads when there is no `HOME`
    assert keeping._env()["HOME"] == str(named), "and the variable git for Windows reads answers for an account with no `HOME`"
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert keeping._env()["HOME"] == str(other), "what is left is the home `poolhouse.home` names"


def test_the_helpers_a_push_to_an_ssh_address_carries_name_the_host_the_address_dials(tmp_path, account, carried):
    """The key git asks of the account for an ssh address is the one the address's host names (`credential.ssh://localhost.helper`), and a
    push carries the account's helper standing there, reset first, of everything the account named nowhere."""
    helper, _marked = _asked(tmp_path, "ssh")
    account("", str(helper))   # the account's helper stands in the bare key, which every host's push carries
    folder, _origin, _ran = _project(tmp_path, "ssh-carried")
    assert keeping.push(str(folder), ["work"], f"ssh://localhost{tmp_path / 'gone.git'}", seconds=10)[0] is False
    [(_command, options)] = carried
    assert credentials(options) == ["credential.helper=", f"credential.helper={helper}", f"{LOCAL}="], \
        f"the account's bare helper, and the host's own key reset last so nothing of another host answers for this one: {options}"
    assert not any(each.split("=", 1)[0] == SCOPED for each in options), "the account's helper for another host is not carried for this one"
    assert keeping._host(f"{SSHED}/origin.git") == SSHED, "and the key git asks is the host of the address it dials"


@pytest.mark.parametrize(("where", "host"), (
    (f"https://{HOSTED}/a/b.git", f"https://{HOSTED}"),
    (f"ssh://git@{HOSTED}/a/b.git", f"ssh://{HOSTED}"),
    ("ssh://git@localhost/origin.git", "ssh://localhost"),   # the address one push of this file dials itself
    (f"git@{HOSTED}:a/b.git", f"ssh://{HOSTED}"),   # scp-style: the transport is ssh, and the path after the colon is no part of the key
    ("https://github.com:8443/a", "https://github.com"),   # the port is no part of the key either
    ("/local/path", ""),   # a repository here is asked nothing of any host
    ("file:///local/repo.git", ""),   # a scheme outside `PROTOCOLS` names no host a push is signed in under
    ("ext::sh -c 'git foo /x'", ""),   # a scheme `PROTOCOLS` allows no transport for starts a program rather than dialling a host
    ("git://h.test/x", "git://h.test"),
))
def test_the_host_a_push_asks_its_helper_under_is_the_one_git_dials(where, host):
    """`_host` is the key git itself matches (`credential.<scheme>://<host>.helper`): the host it dials, with its scheme, and none of `user@`,
    port or path."""
    assert keeping._host(where) == host


def test_the_git_that_reads_the_accounts_places_and_pushes_runs_with_the_accounts_home_even_when_the_process_has_none(tmp_path, monkeypatch):
    """The root cause, as a card runner's environment holds it entirely: a detached process started by the host with no ``HOME`` and no
    ``USERPROFILE`` — nothing git reads of the account's places but the answer of `poolhouse.home`. Every git `keeping` runs is started with
    the account's home, so it reads the account's global configuration and finds the helper the account set there."""
    home = _account(tmp_path / "no-home", "account-home-scoped.sh", "")   # the account's global configuration, naming its helper for `HOSTED`
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: home)   # and `keeping`'s last way of finding it names this folder
    code, found = keeping.network(".", "config", "--global", "--get", SCOPED)
    assert not code and found == "account-home-scoped.sh", f"a git with no home in its environment reads no helper: {code} {found!r}"
    assert keeping._env()["HOME"] == str(home), "and every git of here is started with the account's home"




def origin_at(bare: Path, branch: str) -> str:
    """What the bare repository ``bare`` holds ``branch`` at."""
    return subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                          capture_output=True, text=True, check=True).stdout.strip()
