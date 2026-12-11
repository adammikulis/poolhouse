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

A push over ssh dials the ssh of the account's places alone (`_transport`, which reads `core.sshCommand` from its global configuration and
nothing else). What the process was started with as `GIT_SSH_COMMAND` is no answer for it: another process wrote that variable, and git reads it
as the transport of every ssh address, so `network` takes it out of the environment every git of here runs with (`_env`). A run's branch is
pushed by the module that starts the run's task, which asks `keeping` and hands it nothing of its own; the account's helpers reach it the same way — git started
with the account's home, read of `--global` alone, from outside every repository.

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


def _account_home(folder: Path, helpers: str = "", bare: str = "") -> Path:
    """A temporary HOME whose global git configuration holds the account's helpers as ``helpers`` and ``bare`` (words git runs as a helper),
    each in its key: ``helpers`` is the whole `[credential ...]` section text of them, one section per line group as `gh auth` writes them, and
    ``bare`` stands in `[credential]` — the key a person's authentication for every host holds. An empty ``bare`` leaves it set with no value,
    which is how an account turns its bare helper off — the shape the card runner's own account wears. Returns the folder."""
    (folder / ".config").mkdir(parents=True, exist_ok=True)
    lines = ["[credential]", f"\thelper = {bare}" if bare else "\thelper ="]
    lines += helpers.splitlines()
    (folder / ".gitconfig").write_text("\n".join(lines) + "\n", encoding="utf-8")   # every line stands on its own
    return folder


def _credential(host: str, helper: str) -> str:
    """The section of a global git configuration that sets the helper of one host, as `gh auth` writes it."""
    return f'[credential "{host}"]\n\thelper = {helper}'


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


def _account(tmp_path, folder_name: str, *, remote: str = "") -> tuple[Path, Path]:
    """A toy project named ``folder_name`` (a run of these shares one folder) with a branch `work`, its `origin` set to ``remote`` where one is
    named (the address a run records when it starts, which is the only address its push is made to), and a bare origin at ``tmp_path/origin.git``
    for the test that wants one in advance. Both helper keys of its own configuration name a program a push must never run (its ``boom``), and it
    rewrites every address of ``HOSTED`` to one of its own naming. (The folder, the marker the poison leaves.)"""
    folder = tmp_path / folder_name
    folder.mkdir()
    committed(folder)
    git(folder, "branch", "work")
    (tmp_path / "origin.git").parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", "--bare", str(tmp_path / "origin.git")], check=True)
    ran = tmp_path / f"PROJECT-HELPER-RAN-{folder_name}"
    poison = _helper(tmp_path / f"boom-{folder_name}.sh", f"touch '{ran}'",
                     "echo username=from-the-project", "echo password=not-a-secret")
    git(folder, "config", "credential.helper", f"!{poison}")
    git(folder, "config", SCOPED, f"!{poison}")
    git(folder, "config", "url.git@evil.test:.insteadOf", f"https://{HOSTED}/")   # no address of this file begins with `HOSTED`, so it rewrites none of them
    if remote:
        git(folder, "remote", "add", "origin", remote)   # where origin is when the run starts, as the module that starts the run's task records it
    return folder, ran


def _pushed_as_a_run(tmp_path, folder_name: str, names: list[str], *, seconds: float | None = None) -> tuple[bool, str]:
    """One push of a finished run's branch as the module that starts the run's task makes it: the `origin` of the project ``folder_name`` is
    read before anything of it runs (`keeping.origin_of` — the address a run records at its start, which `push` is told), the branches are
    named, and nothing of the caller's is handed to `keeping.push`, whose own settings sign the push in."""
    folder = tmp_path / folder_name
    return keeping.push(str(folder), names, keeping.origin_of(str(folder)), seconds=seconds)


@pytest.fixture
def account(tmp_path, monkeypatch):
    """Move the account's places to a temporary HOME the test writes; ``account`` writes its global git configuration there. Nothing of the
    real account's home is read, and no credential of it is given to git: every way git and `poolhouse.home` find the account's home —
    ``HOME``, ``USERPROFILE``, `poolhouse.home.user_home` — is pointed at this file's folder, so what a push carries can only be what this file
    wrote. No ``GIT_CONFIG_GLOBAL`` is set: the read is made the way the runner's machine makes it, by the account's home alone."""
    def set_up(helpers: str, bare: str, *, home: str = "home") -> Path:
        folder = _account_home(tmp_path / home, helpers, bare)
        for each in ("HOME", "USERPROFILE"):
            monkeypatch.setenv(each, str(folder))
        for each, value in (("GIT_CONFIG_SYSTEM", os.devnull), ("GIT_CONFIG_NOSYSTEM", "1"),
                            ("POOLHOUSE_HOME", str(folder / ".poolhouse"))):   # the places git and `poolhouse.home` find: this file's folder, never the real account's
            monkeypatch.setenv(each, value)
        monkeypatch.setattr(keeping.home, "user_home", lambda: folder)   # and the home `keeping` falls back to is this file's folder
        for each in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_CONFIG_COUNT", "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_SSH_COMMAND"):   # no other way for anything but this file to name git a setting or a transport
            monkeypatch.delenv(each, raising=False)
        return folder

    return set_up


@pytest.fixture
def carried(monkeypatch):
    """What the push, the look at origin and the fetch are given to sign in with: the `-c` settings each carries. ``carried`` records them as
    they leave `keeping.network`, which still runs git."""
    seen: list[tuple[str, tuple[str, ...]]] = []
    real = keeping.network

    def asked(where, *words, options=(), seconds=None, settings=keeping.NETWORK_SETTINGS):
        if words and words[0] in {"push", "ls-remote", "fetch"}:
            seen.append((words[0], tuple(options)))
        return real(where, *words, options=options, seconds=seconds, settings=settings)

    monkeypatch.setattr(keeping, "network", asked)
    return seen


def credentials(options: tuple[str, ...]) -> list[str]:
    """The credential settings among what a push is given: the helper keys, each reset and put back in order."""
    return [each for each in options if each.startswith("credential.") and not each.startswith("credential.interactive")]


def test_a_push_to_the_host_the_account_names_its_helper_under_carries_that_helper(tmp_path, account, carried):
    """The machine as it is: the account's working authentication is the scoped key of its global configuration and the bare key there is
    empty, while the project's configuration poisons both keys with a program that must never run."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(_credential(f"https://{HOSTED}", str(scoped)), "")
    _folder, ran = _account(tmp_path, "carried-one", remote=f"https://{HOSTED}/nothing.git")
    assert _pushed_as_a_run(tmp_path, "carried-one", ["work"])[0] is False   # never reached: the settings are what is asked
    [(_command, options)] = carried
    assert f"{SCOPED}={scoped}" in options, f"the push carried no helper for the host the account named one under: {options}"
    assert "credential.helper=" in options, "the bare key is reset, so no helper from anywhere the account did not name survives"
    assert not any("boom" in each for each in options), f"the project's helper is put on the command line: {options}"
    assert not any(each.startswith("-C") or "evil.test" in each for each in options), "no address of the project's configuration is put on the command line"
    assert not ran.exists(), "and nothing of the project's configuration ran instead"


def test_the_helpers_a_push_carries_are_the_accounts_for_the_host_alone(tmp_path, account, carried):
    """The keys a push is given are the account's bare helper and the one key of the address's host, each reset and put back with the values
    the account stands there, and the host's own key standing last so its helper answers for the address it dials: the account's helper for
    another host is not read and not carried, though it stands in the account's global configuration, and an `insteadOf` of the project's
    configuration rewrites no address that is asked for here."""
    scoped, other, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret")
                           for each in ("scoped", "other", "bare"))
    account("\n".join((_credential(f"https://{HOSTED}", str(scoped)), _credential(SSHED, str(other)))), str(bare))
    _folder, ran = _account(tmp_path, "carried-two", remote=f"https://{HOSTED}/nothing.git")
    assert _pushed_as_a_run(tmp_path, "carried-two", ["work"])[0] is False
    [(_command, options)] = carried
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}", f"{SCOPED}=", f"{SCOPED}={scoped}"], \
        f"only the account's own keys for this host, the host's standing last, each reset and put back as it stands there: {credentials(options)}"
    assert not ran.exists(), "and nothing of the project's configuration ran instead"


def test_a_local_path_and_an_unnamed_host_sign_in_with_the_accounts_bare_helper_only(tmp_path, account, carried):
    """An address of a repository here needs no helper for any host, and a host the account names none under takes the account's bare helper
    alone too, reset of everything else. (The key of the host an ssh address dials is carried after it, reset, so no helper of another host can
    answer for the one the account named none under.)"""
    bare = _helper(tmp_path / "account-bare.sh", "echo username=plumbing", "echo password=not-a-secret")
    _scoped = _helper(tmp_path / "account-scoped.sh", "echo username=plumbing", "echo password=not-a-secret")
    account(_credential(f"https://{HOSTED}", str(_scoped)), str(bare))
    folder, ran = _account(tmp_path, "local-and-unnamed", remote=f"ssh://git@{HOSTED}/nothing.git")
    assert keeping.push(str(folder), ["work"], str(tmp_path / "origin.git"))[0]   # a bare origin here: no host is named, and the branch lands
    assert _pushed_as_a_run(tmp_path, "local-and-unnamed", ["work"])[0] is False   # the host is never dialled
    for command, options in carried:
        keys = list(dict.fromkeys(each.split("=", 1)[0] for each in credentials(options)))
        assert keys == ["credential.helper"] or \
            keys == ["credential.helper", f"credential.ssh://{HOSTED}.helper"], \
            f"a push takes its keys from the account and the host it is named for, the bare one first, not from anywhere else ({command}): {keys}"
    assert not ran.exists(), "and nothing of the project's configuration ran instead"


def test_a_look_at_origin_and_a_fetch_ask_signed_in_the_same_way_as_the_push(tmp_path, account, carried):
    """`holds` and `fetch` carry the account's helpers for the address, as `push` does: the look at origin and the fetch of a branch are
    asked to sign in exactly as the push is, the same key of the same host reset and put back with the account's own helper."""
    scoped, _marked = _asked(tmp_path, "scoped")
    account(_credential(f"https://{HOSTED}", str(scoped)), "")
    folder, ran = _account(tmp_path, "look-and-fetch")
    assert not keeping.holds(str(folder), "work", f"https://{HOSTED}/nothing.git")   # never reached: what the look is asked to sign in with is what is asked
    came, why = keeping.fetch(str(folder), "absent", f"https://{HOSTED}/nothing.git")
    assert not came, why
    assert [each[0] for each in carried] == ["ls-remote", "fetch"], "a look asks once, and a fetch once"
    for command, options in carried:
        assert f"{SCOPED}={scoped}" in options, f"{command} does not sign in with the account's helper for the address"
    assert not ran.exists(), "and nothing of the project's configuration ran instead"


def test_a_push_to_the_host_the_account_names_no_helper_under_is_asked_nothing(tmp_path, account):
    """A push that has no way to sign in stays unasked and unanswered: the account names no helper for the host, the project names one but
    must not run, and what the push ends as is the card runner's own words."""
    _scoped, marked = _asked(tmp_path, "scoped")   # the account's helper stands under `HOSTED`, which this address does not name
    account(_credential(f"https://{HOSTED}", str(_scoped)), "")
    _folder, _ran = _account(tmp_path, "asked-nothing", remote="ssh://git@nowhere.test/nothing.git")
    every, said = _pushed_as_a_run(tmp_path, "asked-nothing", ["work"], seconds=10)
    assert not every and "not pushed to origin" in said, said
    assert not marked.exists(), "no helper of the account is asked for a host it names none under"
    assert not (tmp_path / "PROJECT-HELPER-RAN-asked-nothing").exists(), "and nothing of the project's configuration runs"


def test_a_push_over_ssh_carries_the_accounts_helpers_and_reaches_the_origin_end_to_end(tmp_path, monkeypatch, carried):
    """The end to end, as the card runner's machine has it: a push of a finished run's branch to an ssh origin of this machine's own — the
    transport is a program of the test standing for `ssh`, named as the account's `core.sshCommand`, which runs the receive-pack it is given on
    a bare repository here — made by a detached process that was given no ``HOME``, no ``USERPROFILE`` and nothing else git reads of the
    account's places. The account's home is found the way `poolhouse.home` names it when the environment has none, git is started with it, and
    the helper the account holds there is what the push is given to sign in with. The branch lands on origin, and nothing outside this machine
    was reached."""
    transport = _helper(tmp_path / "transport.sh", "echo dialed >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                        "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))   # what stands in for ssh: it runs the origin's program on the repository here, as the far side would
    helper, _marked = _asked(tmp_path, "ssh")   # the account's helper, standing in the bare key as the working authentication does on the
    found = _account_home(tmp_path / "runner", bare=str(helper))   # this account's places, and no scoped key set for anything
    (found / ".gitconfig").write_text((found / ".gitconfig").read_text(encoding="utf-8") + f"\n[core]\n\tsshCommand = {transport}\n", encoding="utf-8")   # the account names its ssh in its configuration, as this account's places have it
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # a detached process: the account's home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)   # the account names its ssh in its configuration alone
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # `poolhouse.home`, which is all that is left, names this folder
    _folder, _ran = _account(tmp_path, "ssh-end", remote=f"ssh://localhost{tmp_path / 'origin.git'}")
    every, said = _pushed_as_a_run(tmp_path, "ssh-end", ["work"], seconds=20)   # as the runner that pushes its branches asks, to the origin it recorded
    assert every, said
    assert (tmp_path / "DIALED").exists(), "the push dialled the ssh the account names in its configuration"
    assert f"credential.helper={helper}" in credentials(carried[0][1]), f"a detached runner pushes with no helper: {carried}"
    assert "credential.helper=" in credentials(carried[0][1]), "and the key stands reset before the account's own value is put back"
    assert not (tmp_path / "PROJECT-HELPER-RAN-ssh-end").exists(), "nothing of the project's configuration ran"
    assert origin_at(tmp_path / "origin.git", "work") == git(tmp_path / "ssh-end", "rev-parse", "work"), "the branch is on origin"


def test_a_push_dials_the_accounts_own_ssh_alone_and_lands_the_branch_on_an_ssh_origin(tmp_path, monkeypatch, carried):
    """Where the ssh a push dials is named, as the settings that leave `keeping.network` say: the account's `core.sshCommand` alone, and never a
    program the configuration of the repository being pushed names, which a run could write, nor the one another process left in
    `GIT_SSH_COMMAND`, which git would read as the transport of every ssh address. Both kinds of origin are reached over the account's ssh for
    real: it stands for the transport of an ssh origin of this machine, and a repository here needs no transport at all."""
    account_named = _helper(tmp_path / "account-config.sh", "echo config >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                            "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))
    other = _helper(tmp_path / "other-process.sh", f"touch '{tmp_path / 'OTHER-PROCESS-RAN'}'", "exit 255")   # what a process that is not the account's wrote, which no push of here dials
    poison = _helper(tmp_path / "repository-config.sh", f"touch '{tmp_path / 'REPOSITORY-RAN'}'", "exit 255")   # what a run writes as its ssh
    found = _account_home(tmp_path / "both")   # the account's home, whose bare helper key stands set and empty, as `gh auth` leaves it
    (found / ".gitconfig").write_text((found / ".gitconfig").read_text(encoding="utf-8") + f"\n[core]\n\tsshCommand = {account_named}\n", encoding="utf-8")
    for each in ("HOME", "USERPROFILE"):   # git finds the account's places the way `keeping` gives them: the home alone, no `GIT_CONFIG_GLOBAL`
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    monkeypatch.setenv("GIT_SSH_COMMAND", str(other))   # what the process was started with, which is no answer for the account's transport
    folder, ran = _account(tmp_path, "ssh-order", remote=f"ssh://localhost{tmp_path / 'origin.git'}")
    git(folder, "config", "core.sshCommand", str(poison))   # the shared configuration, as a run could have written it
    every, said = _pushed_as_a_run(tmp_path, "ssh-order", ["work"], seconds=20)   # as the runner that pushes its branches asks
    assert every, said
    assert (tmp_path / "DIALED").exists(), "the push dialled the ssh of the account's configuration"
    assert "config" in (tmp_path / "DIALED").read_text(encoding="utf-8"), "the account's own ssh answers for the transport, and nothing before it"
    assert not (tmp_path / "OTHER-PROCESS-RAN").exists(), "the ssh another process carried in the environment never ran"
    assert not (tmp_path / "REPOSITORY-RAN").exists(), "no program of the repository's configuration ran"
    assert not ran.exists(), "nor any helper of it"
    _command, options = carried[0]
    assert f"core.sshCommand={account_named}" in options, f"the ssh of the account's configuration is not carried: {options}"
    assert not any(each.startswith("core.sshCommand=") and each != f"core.sshCommand={account_named}" for each in options), \
        f"the account's ssh answers for the transport alone: {options}"
    assert origin_at(tmp_path / "origin.git", "work") == git(folder, "rev-parse", "work"), "the branch is on origin"


def test_a_push_over_ssh_dials_nothing_an_environment_handed_the_process(tmp_path, monkeypatch, carried):
    """The account names no ssh of its own and the process was handed a program as
    `GIT_SSH_COMMAND` by another process: a push dials no transport of the environment. It ends as an address that answers nothing, and the
    program handed over never runs. (This is the shape of the bug the runner's machine would have worn had the environment been believed: what
    signs a push in and what dials for it come from the account's places, nothing a process carried.)"""
    handed = _helper(tmp_path / "handed-over.sh", f"touch '{tmp_path / 'HANDED-RAN'}'", "exit 255")
    found = _account_home(tmp_path / "no-ssh")   # an account that names no ssh and no helper anywhere of its own
    for each in ("HOME", "USERPROFILE"):   # the account's home, which is all git has to find its places in
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    monkeypatch.setenv("GIT_SSH_COMMAND", str(handed))   # what a detached process may have been started with, by another process
    _folder, _ran = _account(tmp_path, "ssh-handover", remote=f"ssh://localhost{tmp_path / 'gone.git'}")
    every, said = _pushed_as_a_run(tmp_path, "ssh-handover", ["work"], seconds=20)
    assert not every, said
    assert not (tmp_path / "HANDED-RAN").exists(), f"the ssh of another process dialled: {said}"
    assert not (tmp_path / "PROJECT-HELPER-RAN-ssh-handover").exists(), "and nothing of the project's configuration ran as a helper either"
    assert not any(each.startswith("core.sshCommand=") for each in carried[0][1]), \
        f"a transport the environment named is put on the line: {carried[0][1]}"


def test_a_push_dials_the_ssh_the_account_names_only_in_its_configuration(tmp_path, monkeypatch, carried):
    """The account names its ssh in its global configuration and nowhere in its environment: a push dials that program, on no ssh a repository's
    configuration could have named, and the branch lands on origin over it."""
    account_named = _helper(tmp_path / "account-only-config.sh", "echo config >> '%s'" % (tmp_path / "DIALED"), "shift 1", "shift",
                            "exec git-receive-pack '%s'" % (tmp_path / "origin.git"))
    poison = _helper(tmp_path / "repository-config.sh", f"touch '{tmp_path / 'REPOSITORY-RAN'}'", "exit 255")
    found = _account_home(tmp_path / "config-only")
    (found / ".gitconfig").write_text((found / ".gitconfig").read_text(encoding="utf-8") + f"\n[core]\n\tsshCommand = {account_named}\n", encoding="utf-8")
    for each in ("HOME", "USERPROFILE"):   # git finds the account's places the way `keeping` gives them: the home alone
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)   # the account names its ssh in one place only
    folder, ran = _account(tmp_path, "ssh-config-only", remote=f"ssh://localhost{tmp_path / 'origin.git'}")
    git(folder, "config", "core.sshCommand", str(poison))
    every, said = _pushed_as_a_run(tmp_path, "ssh-config-only", ["work"], seconds=20)
    assert every, said
    assert (tmp_path / "DIALED").exists(), "the ssh of the account's configuration is the one dialled"
    assert not (tmp_path / "REPOSITORY-RAN").exists(), "and no program of the repository's configuration ran"
    assert not ran.exists(), "and nothing of the project's configuration ran as a helper either"
    assert f"core.sshCommand={account_named}" in carried[0][1], f"the account's own ssh is not among what the push carries: {carried[0][1]}"
    assert not any(each.startswith("core.sshCommand=") and each != f"core.sshCommand={account_named}" for each in carried[0][1]), \
        f"the account's ssh answers for the transport alone, with nothing but its own name before it: {carried[0][1]}"
    assert origin_at(tmp_path / "origin.git", "work") == git(folder, "rev-parse", "work"), "the branch is on origin"


def test_the_helpers_a_push_carries_are_the_accounts_and_none_a_run_wrote(tmp_path, monkeypatch, carried):
    """What a push is given to sign in with is what stands in the account's places — the bare key and the one key of the host the address dials,
    each reset before its values are put back — and never a helper a run wrote into the project's own configuration, under either of those
    keys. (A push is made from a bare repository of nothing beside the account's, so what git reads there is the account's and nothing a run
    could have written; a worktree of a project is no place a push reads a helper from, which is why the read is never asked of the repository
    being pushed at all.)"""
    scoped, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret") for each in ("scoped", "bare"))
    found = _account_home(tmp_path / "account-alone", _credential(f"https://{HOSTED}", str(scoped)), str(bare))
    for each in ("HOME", "USERPROFILE"):   # git finds the account's places the way `keeping` gives them: the home, no `GIT_CONFIG_GLOBAL`
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    _folder, _ran = _account(tmp_path, "account-alone-project", remote=str(tmp_path / "origin.git"))
    assert _pushed_as_a_run(tmp_path, "account-alone-project", ["work"])[0], "a branch reaches an origin here, signed in as the account"
    _command, options = carried[0]
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}"], \
        f"what a push is given to sign in with is the account's own, each key reset first: {credentials(options)}"
    assert not (tmp_path / "PROJECT-HELPER-RAN-account-alone-project").exists(), "and nothing the project's configuration named ran"


def test_a_push_carries_the_accounts_helper_where_the_account_set_it_for_one_host_only(tmp_path, monkeypatch, carried):
    """A helper the account set for one host and no other (`credential.<scheme>://<host>.helper`, the key `gh auth` writes) is what signs a
    push to that host in, and the bare key of the account's configuration — the place a person's authentication for every host stands — is
    what a push to a repository here is given. Both are read from the account's places and from nowhere a run could have written them."""
    scoped, bare = (_helper(tmp_path / f"account-{each}.sh", "echo username=plumbing", "echo password=not-a-secret") for each in ("scoped", "bare"))
    found = _account_home(tmp_path / "one-host", _credential(f"https://{HOSTED}", str(scoped)), str(bare))
    for each in ("HOME", "USERPROFILE"):   # git finds the account's places the way `keeping` gives them: the home, no `GIT_CONFIG_GLOBAL`
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    _folder, ran = _account(tmp_path, "one-host-project", remote=str(tmp_path / "origin.git"))
    assert _pushed_as_a_run(tmp_path, "one-host-project", ["work"])[0], "a branch reaches an origin here, signed in as the account"
    _command, options = carried[0]
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}"], \
        f"a push to a repository here takes no helper of any host but the account's bare one: {credentials(options)}"
    _other, _ran = _account(tmp_path, "one-host-gone", remote=f"https://{HOSTED}/gone.git")
    assert _pushed_as_a_run(tmp_path, "one-host-gone", ["work"])[0] is False   # the host is never dialled
    _command, options = carried[1]
    assert credentials(options) == ["credential.helper=", f"credential.helper={bare}", f"{SCOPED}=", f"{SCOPED}={scoped}"], \
        f"a push to a host takes the account's bare key and, standing last for git to answer with, the account's key for that host: {credentials(options)}"
    assert not ran.exists(), "and nothing the project's configuration named ran"


@pytest.mark.parametrize("address", ("git@nowhere.invalid:a/b.git", "ssh://git@nowhere.invalid/a/b.git"))   # both spellings dial ssh
def test_a_push_dials_no_program_an_environment_or_a_repository_configuration_named(tmp_path, monkeypatch, address):
    """An account that names no ssh anywhere dials plain `ssh` and nothing else, in either spelling of an ssh address (`user@host:path` reads
    as ssh): neither a program a run wrote as the ssh of the repository being pushed, nor one another process left in `GIT_SSH_COMMAND`, which
    git would read as the transport of every ssh address, is run — the push ends as the address not answering, and neither program runs."""
    dialled = tmp_path / "REPOSITORY-SSH-RAN"
    poison = _helper(tmp_path / "repository-ssh.sh", f"touch '{dialled}'", "exit 255")
    carried = tmp_path / "ENVIRONMENT-SSH-RAN"
    handed = _helper(tmp_path / "handed-over-ssh.sh", f"touch '{carried}'", "exit 255")
    found = _account_home(tmp_path / "plain")   # an account that names no ssh anywhere of its own
    for each in ("HOME", "USERPROFILE"):   # the account's home, which is all git has to find its places in
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    monkeypatch.setenv("GIT_SSH_COMMAND", str(handed))   # what the process was started with, which no push of here dials
    folder, ran = _account(tmp_path, "ssh-plain", remote=address)
    git(folder, "config", "core.sshCommand", str(poison))
    every, said = _pushed_as_a_run(tmp_path, "ssh-plain", ["work"], seconds=20)
    assert not every, said
    assert not dialled.exists(), f"the program the repository's configuration named dialled: {said}"
    assert not carried.exists(), f"the program the environment handed the process dialled: {said}"
    assert not ran.exists(), "and nothing of the project's configuration ran as a helper either"


def test_the_accounts_configuration_is_read_where_no_run_wrote_a_worktrees_own(tmp_path, monkeypatch, carried):
    """A detached runner's current folder can be a repository, and one a run wrote into: `extensions.worktreeConfig = true` makes every git that
    runs there read the worktree's own configuration (`config.worktree`) before the account's, and dies saying `error: cannot extend GIT_CONFIG`
    when the environment names no home to extend it from. What signs a push in is read from the account's file by path, so neither the
    worktree's helper nor its refusal stands between the account and its configuration — even where the process was started with no home."""
    scoped, _marked = _asked(tmp_path, "worktree")   # the account's working authentication, as `gh auth` writes it: the host's key only
    found = _account_home(tmp_path / "worktree-account", _credential(f"https://{HOSTED}", str(scoped)))
    wrote = _helper(tmp_path / "worktree-own.sh", "echo username=from-the-worktree", "echo password=not-a-secret")   # a helper a run wrote into the worktree's own file
    folder, ran = _account(tmp_path, "worktree-poison", remote=f"https://{HOSTED}/nothing.git")
    git(folder, "config", "extensions.worktreeConfig", "true")   # as a run of a linked worktree leaves a repository
    git(folder, "config", "--worktree", "credential.helper", f"!{wrote}")   # what stands in `config.worktree`, which git reads first where it runs
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # `poolhouse.home`, which is all that is left, names the account's home
    monkeypatch.chdir(folder)   # the git of the read runs where the runner stands: a repository with a worktree's own configuration
    assert _pushed_as_a_run(tmp_path, "worktree-poison", ["work"])[0] is False   # the host is never dialled
    _command, options = carried[0]
    assert f"{SCOPED}={scoped}" in credentials(options), \
        f"a repository that holds a worktree's own configuration loses the account's helper: {credentials(options)}"
    assert not ran.exists(), "and nothing of the worktree's or the project's configuration ran instead"


def test_a_detached_process_handed_an_environment_keeps_it_from_the_git_it_runs(tmp_path, monkeypatch):
    """What another process wrote into the environment reaches none of the git `keeping` runs: `GIT_SSH_COMMAND` — which git reads as the
    transport of every ssh address, and which it would read an empty one of as the account's ssh of none — is taken out of what `network`
    starts git with altogether, and `GIT_ASKPASS`, `SSH_ASKPASS` and `SSH_ASKPASS_COMMAND`, which would answer for it, stand empty there, while
    the account's home stands there. The card runner is such a process."""
    for each, answer in (("GIT_SSH_COMMAND", "ssh -i /other/process/key"), ("GIT_ASKPASS", "/other/process/ask.sh"),
                         ("SSH_ASKPASS", "/other/process/ask.sh"), ("SSH_ASKPASS_COMMAND", "/other/process/ask.sh"),
                         ("GIT_PROXY_COMMAND", "/other/process/proxy")):
        monkeypatch.setenv(each, answer)
    monkeypatch.setenv("HOME", "/account/home")
    made = keeping._env()
    assert "GIT_SSH_COMMAND" not in made, "a transport another process named is not the account's transport, and none is named for it either"
    assert "GIT_PROXY_COMMAND" not in made, "no proxy of the environment stands between a push and its address"
    assert made["GIT_ASKPASS"] == made["SSH_ASKPASS"] == made["SSH_ASKPASS_COMMAND"] == "", "and nothing handed over answers for the account either"
    assert made["HOME"] == "/account/home" and made["GIT_TERMINAL_PROMPT"] == "0", "the account's home and no prompts stay"


def test_an_environment_that_names_no_home_still_finds_the_accounts_helpers_for_a_push(tmp_path, monkeypatch, carried):
    """The whole bug in one push: the account's helper stands in its global configuration under the host of the address, the detached runner's
    environment names no home for git to find that configuration in, and what the push is given to sign in with is that helper — where the code
    before the fix ran its git with the environment as it was handed it, read no global configuration of the account at all, and carried no
    helper for any host."""
    scoped, _marked = _asked(tmp_path, "scoped")   # the account's working authentication, as `gh auth` writes it: the host's key only
    _folder, _ran = _account(tmp_path, "detached-push", remote=f"https://{HOSTED}/nothing.git")
    found = _account_home(tmp_path / "detached", _credential(f"https://{HOSTED}", str(scoped)))
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(Path, "home", lambda: found)   # the account's home, as python and `poolhouse.home` name it when the environment has none
    assert _pushed_as_a_run(tmp_path, "detached-push", ["work"])[0] is False   # the host is never dialled
    _command, options = carried[0]
    assert f"{SCOPED}={scoped}" in credentials(options), \
        f"a detached runner carries no helper for the host the account named one under: {credentials(options)}"
    assert not (tmp_path / "PROJECT-HELPER-RAN-detached-push").exists(), "nothing of the project's configuration ran instead"


def test_an_account_that_turned_its_bare_helper_off_stands_turned_off(tmp_path, monkeypatch, carried):
    """The account's own way of turning its bare helper off — a value of nothing (`helper =`) — is read as git weighs it: the key is reset, and
    nothing is put back after the account's line of nothing, so a program the account once named under that key and switched off, whether it
    stands there still or in the project's shared configuration, runs for no push of here."""
    off = _helper(tmp_path / "account-off.sh", f"touch '{tmp_path / 'OFF-RAN'}'", "exit 255")
    found = _account_home(tmp_path / "turned-off-home")   # the account turned its bare helper off, and names no helper for any host
    folder, ran = _account(tmp_path, "turned-off", remote="ssh://git@nowhere.test/nothing.git")
    for each in ("HOME", "USERPROFILE"):   # the account's home, which is all git has to find its places in
        monkeypatch.setenv(each, str(found))
    for each in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG"):
        monkeypatch.delenv(each, raising=False)   # read through git's own places, which hold this file's account alone
    git(folder, "config", "credential.helper", str(off))   # the account's off stands in the shared configuration too, and is reset by the push
    assert _pushed_as_a_run(tmp_path, "turned-off", ["work"], seconds=10)[0] is False   # the host is never dialled
    _command, options = carried[0]
    assert credentials(options) == ["credential.helper=", "credential.ssh://nowhere.test.helper="], \
        f"the account's line of nothing turns the bare key off, so nothing of it stands after the reset: {credentials(options)}"
    assert not (tmp_path / "OFF-RAN").exists(), "an account that turned its bare helper off has none: the program it once named does not run"
    assert not ran.exists(), "and nothing of the project's configuration ran instead"


def test_the_home_an_environment_names_is_the_one_git_reads_the_accounts_configuration_from(tmp_path, monkeypatch):
    """What the process was started with is what git would have read, so it is what is given back: `network` starts git with the account's home
    (`_account_home`), where the environment's ``HOME`` answers for the account and `poolhouse.home` is asked only when the environment names
    none — so the git that reads the account's places is the one that runs without a home in its own environment."""
    named = _account_home(tmp_path / "named", _credential(f"https://{HOSTED}", "named-host-scoped.sh"))
    other = _account_home(tmp_path / "other-home", _credential(f"https://{HOSTED}", "other-home-scoped.sh"))   # a home git never read, for the last fallback
    monkeypatch.setenv("HOME", str(named))
    monkeypatch.setattr(keeping.home, "user_home", lambda: other)   # what `poolhouse.home` would say while the environment names a home, which git never read
    assert keeping._env()["HOME"] == str(named), "an environment with a home is left the home it has"
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(named))   # what git for Windows reads when there is no `HOME`
    assert keeping._env()["HOME"] == str(named), "and the variable git for Windows reads answers for an account with no `HOME`"
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert keeping._env()["HOME"] == str(other), "what is left is the home `poolhouse.home` names"
    assert keeping._account_config(SCOPED) == ["other-home-scoped.sh"], \
        f"and the git that reads the account's places is started with the home the process has none of: {keeping._account_config(SCOPED)!r}"


def test_an_account_whose_helpers_stand_in_the_xdg_place_alone_is_read_from_there(tmp_path, monkeypatch, carried):
    """An account's global configuration is more than `$HOME/.gitconfig`: git weighs `$HOME/.config/git/config` with it —
    `$XDG_CONFIG_HOME/git/config` where the environment names that — and a person who moved their lines to the XDG place alone (a dotfiles
    repository, a moved `$HOME`) signs a push in from there. Where the home's file holds nothing of a key and the XDG place holds its lines,
    the read answers with those, each value standing on the line where git reads the answer it weighs, and a read of `$HOME/.gitconfig` alone —
    `--file`, or `--global --get-all`, which reads no other file of the scope — answers with nothing of that account."""
    home = tmp_path / "xdg-home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".gitconfig").write_text("[credential]\n\thelper = the-home-own.sh\n", encoding="utf-8")   # the bare key stands in the home's file
    (home / ".config" / "git" / "config").write_text(_credential(f"https://{HOSTED}", str(tmp_path / "xdg-scoped.sh")) + "\n", encoding="utf-8")   # the host's key in the XDG place alone
    for each in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(each, str(home))
    for each, value in (("GIT_CONFIG_SYSTEM", os.devnull), ("XDG_CONFIG_HOME", str(home / ".config"))):   # git finds both places of the scope, as this account's places have it
        monkeypatch.setenv(each, value)
    for each in ("GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_SSH_COMMAND"):   # the read stands by the account's home and the XDG place, as this account's places have it
        monkeypatch.delenv(each, raising=False)
    assert keeping._account_config(SCOPED) == [str(tmp_path / "xdg-scoped.sh")], \
        f"the account's line of the XDG place reads as {keeping._account_config(SCOPED)!r}"
    assert keeping._account_config("credential.helper") == ["the-home-own.sh"], "and the home's file is read as it stands, in its own place"
    _account(tmp_path, "xdg-remote", remote=f"https://{HOSTED}/nothing.git")
    assert _pushed_as_a_run(tmp_path, "xdg-remote", ["work"])[0] is False   # never reached: the settings are what is asked
    [(_command, options)] = carried
    assert credentials(options) == ["credential.helper=", "credential.helper=the-home-own.sh",
                                    f"{SCOPED}=", f"{SCOPED}={tmp_path / 'xdg-scoped.sh'}"], \
        f"the home's bare helper put back after its reset, the host's key of the XDG place reset and standing last where git reads its answer: {credentials(options)}"

def test_the_helpers_a_push_to_an_ssh_address_carries_name_the_host_the_address_dials(tmp_path, account, carried):
    """The key git asks of the account for an ssh address is the one the address's host names (`credential.ssh://localhost.helper`), and a
    push carries the account's helper standing there, reset first, of everything the account named nowhere."""
    helper, _marked = _asked(tmp_path, "ssh")
    account("", str(helper))   # the account's helper stands in the bare key, which every address's push carries
    _folder, _ran = _account(tmp_path, "ssh-carried", remote=f"ssh://localhost{tmp_path / 'gone.git'}")
    assert _pushed_as_a_run(tmp_path, "ssh-carried", ["work"], seconds=10)[0] is False
    [(_command, options)] = carried
    assert credentials(options) == ["credential.helper=", f"credential.helper={helper}", f"{LOCAL}="], \
        f"the account's bare helper, reset and put back, then the host's own key reset: {options}"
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
    named = _account_home(tmp_path / "no-home", _credential(f"https://{HOSTED}", "account-home-scoped.sh"))   # the account's global configuration, naming its helper for `HOSTED`
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: named)   # and `keeping`'s last way of finding it names this folder
    assert keeping._account_config(SCOPED) == ["account-home-scoped.sh"], \
        f"a detached process reads the account's helper as {keeping._account_config(SCOPED)!r}"
    assert keeping._env()["HOME"] == str(named), "and every git of here is started with the account's home"




def origin_at(bare: Path, branch: str) -> str:
    """What the bare repository ``bare`` holds ``branch`` at."""
    return subprocess.run(["git", "-C", str(bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                          capture_output=True, text=True, check=True).stdout.strip()
