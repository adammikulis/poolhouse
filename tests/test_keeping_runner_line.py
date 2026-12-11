"""The runner's own line against an origin of the test's own: a detached push that signs itself in and lands the branch.

The module that starts the run's task pushes a finished run's branch with `keeping.push`, giving it the address it recorded when the run started, the branch,
and nothing else, and looks at origin the same way with `keeping.holds`. The push's git is started by a detached process — with no
``HOME`` of its own, the account's places read from `poolhouse.home` — and the settings that sign it in and name its transport come from
`keeping`'s read of the account's places alone: never the repository being pushed, whose configuration a run writes, and never what
another process left in the environment. These tests drive that line end to end against origins standing on this machine, at paths of the
test's own naming, and to an address of a host of their own naming that no git of them reaches: one over an ssh of the test's making that
the test's account names in its own configuration, so no real host is dialled and nothing of the real account is read, named or given to
anything. What a run wrote into the project's configuration — its own helper, an `insteadOf` of its own, a worktree's own file among them —
and what another process left in `GIT_SSH_COMMAND` are what these tests make sure the push never uses."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from poolhouse import keeping

OFF = "off.invalid"   # a host of these tests' own naming, named in an address and dialled by none of them
HOST = f"credential.ssh://{OFF}.helper"   # the key of the one host these tests dial over their own transport (git's own match: `credential.<scheme>://<host>.helper`)
SCOPED = f"credential.https://{OFF}.helper"   # the key of the host of these tests' naming that a push dials over https, and of none other


def _git(folder: Path, *words: str) -> str:
    """``git`` ``words`` in ``folder``, its output; it must succeed."""
    done = subprocess.run(("git", *words), cwd=folder, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _bare(tmp_path: Path, name: str) -> Path:
    """A bare repository to push a branch to, standing on this machine at a path of the test's own naming."""
    origin = tmp_path / f"{name}.git"
    subprocess.run(("git", "init", "--quiet", "--bare", str(origin)), check=True)
    return origin


def _there(where: Path, name: str) -> str:
    """What ``where`` holds under `refs/heads/<name>`, or empty where it holds no such branch."""
    return subprocess.run(("git", f"--git-dir={where}", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"),
                          capture_output=True, text=True).stdout.strip()


def _helper(path: Path, *lines: str) -> Path:
    """A program of the test that runs ``lines``: a decoy answer and the marker of what ran. It holds no credential."""
    path.write_text("#!/bin/sh\n" + "".join(f"{each}\n" for each in lines), encoding="utf-8")
    path.chmod(0o755)
    return path


def _asked(tmp_path: Path, name: str) -> tuple[Path, Path]:
    """The account's own helper, as a program that touches ``name`` when git asks it and answers with a decoy. (Its path, the marker.)"""
    asked = tmp_path / f"ASKED-{name}"
    return _helper(tmp_path / f"account-{name}.sh", f"touch '{asked}'",
                   "echo username=plumbing", "echo password=not-a-secret"), asked


def _ssh_of_the_account(tmp_path: Path) -> Path:
    """The transport the account names in its own configuration: what git asks an ssh for is the host and the command to run on it —
    `git-upload-pack '<path>'` or `git-receive-pack '<path>'` — and this answers for a host of these tests' naming by running that command
    here, on the path the command carries. No real host is dialled; the origin is a repository of the test's own path."""
    ssh = tmp_path / "account-own-ssh.sh"
    return _helper(ssh,
                   "last=$(printf '%s\\n' \"$@\" | tail -1)",   # the command git asked for, as one word of the shell
                   "name=$(printf '%s\\n' \"$last\" | cut -d' ' -f1)",   # the program it asked for, which names no path of its own
                   "path=$(printf '%s\\n' \"$last\" | cut -d' ' -f2- | sed \"s/^ *//; s/^[\\\"']//; s/[\\\"']$//\")",   # the repository's path, as git quoted it
                   "case $name in git-upload-pack|git-receive-pack) ;; *) echo \"the transport of the test runs no $name\" >&2; exit 129;; esac",
                   "exec git \"${name#git-}\" \"$path\"")   # `git upload-pack` or `git receive-pack` of git's own, on the test's path


def _home_of(tmp_path: Path, name: str, *, lines: list[str]) -> Path:
    """A temporary HOME whose global git configuration holds ``lines``: the account's bare `credential.helper` — `helper =` with nothing after
    it is the account's line of nothing, which turns it off — its helper under the key of one host (`credential.<scheme>://<host>.helper`, as
    `gh auth` writes it), and its own transport (`core.sshCommand`), each where a caller names one."""
    folder = tmp_path / name
    (folder / ".config").mkdir(parents=True, exist_ok=True)
    (folder / ".gitconfig").write_text("\n".join(lines) + "\n", encoding="utf-8")   # every line stands on its own
    return folder


def _project(tmp_path: Path, name: str, *, origin: str) -> tuple[Path, Path]:
    """A toy project named ``name``: its branch `work` holds the commit a finished run left, its `origin` is ``origin`` as the run records
    it at its start, and both of its helper keys name a program no push of here may run. (The folder, the marker it leaves.)"""
    folder = tmp_path / name
    folder.mkdir()
    _git(folder, "init", "--quiet", "--initial-branch=main")
    (folder / "made.py").write_text("print('made')\n", encoding="utf-8")
    _git(folder, "add", "made.py")
    _git(folder, "-c", "user.email=keeping@tests.test", "-c", "user.name=keeping", "commit", "-q", "-m", "made")
    _git(folder, "branch", "work")
    _git(folder, "remote", "add", "origin", origin)   # where origin is when the run starts, as the module that starts the run's task records it
    ran = tmp_path / f"PROJECT-HELPER-RAN-{name}"
    poison = _helper(tmp_path / f"boom-{name}.sh", f"touch '{ran}'", "echo username=from-the-project", "echo password=not-a-secret")
    _git(folder, "config", "credential.helper", f"!{poison}")   # the bare key, as a run leaves it
    _git(folder, "config", HOST, f"!{poison}")   # and this host's own key, which a push of here must answer from the account alone
    return folder, ran


def _worktree_of_the_run(tmp_path: Path, folder: Path) -> Path:
    """The linked worktree a run of the project works in, with `extensions.worktreeConfig` open and its own file naming a helper — what a
    run of a worktree leaves the repository holding."""
    work = tmp_path / f"{folder.name}-worktree"
    _git(folder, "worktree", "add", "--quiet", str(work), "work")
    _git(work, "config", "extensions.worktreeConfig", "true")
    _git(work, "config", "--worktree", "credential.helper", "!/the/worktrees/own/helper")
    return work


def _detached(tmp_path: Path, monkeypatch, account_home: Path) -> None:
    """Take the home out of the process's environment, hand it another process's transport, askpass and the path of a configuration file to
    read, and name the account's home `poolhouse.home` and `Path.home`: the card runner's environment as the host started it, and as the
    machine that runs the next one leaves it."""
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    for each in ("GIT_SSH_COMMAND", "GIT_ASKPASS", "SSH_ASKPASS", "SSH_ASKPASS_COMMAND", "SSH_ASKPASS_REQUIRE", "SSH_TTY"):
        monkeypatch.delenv(each, raising=False)   # the transport and the askpass a process was started with are gone, as the runner's machine has them:
        # `network` takes what stands there out of git's environment (`_env`), and `test_a_detached_push_takes_the_environments_transport_out_of_git`
        # hands a standing one to it
    handed = tmp_path / "file-of-another-process"   # a configuration the environment names by path, which stands among no account's places
    handed.write_text('[credential "https://named-in-a-test.invalid"]\n\thelper = /the/file-of-another-process\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(handed))   # and where the environment does name one, git reads no file of another process in place of the account's places (`_env`)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(handed))
    monkeypatch.setattr(keeping.home, "user_home", lambda: account_home)   # `poolhouse.home`, which is all that is left, names this folder
    monkeypatch.setattr(Path, "home", lambda: account_home)   # and what python names the account's home when the environment has none


@pytest.fixture
def pushed(monkeypatch):
    """`keeping.push` as the runner's line calls it — the folder, the branch, the address, no `options` — with the runner's look at origin
    (`holds`) before it, all watched: ``(the push's answer and what it said, the look's answer, the settings the gits that dialled the
    address were given)``. Every origin of these tests stands on this machine or is an address no git of them reaches."""
    monkeypatch.setattr(keeping, "PUSH_S", 20)   # an origin these tests stand on answers within this
    monkeypatch.setattr(keeping, "HOLDS_S", 8)

    def of(tmp_path: Path, folder: Path, address: str, branch: str = "work") -> tuple[tuple[bool, str], bool, list[tuple[str, ...]]]:
        seen: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
        real = keeping.network

        def spy(where: str, *words: str, options: tuple[str, ...] = (), seconds: float | None = None,
                settings: tuple[str, ...] = keeping.NETWORK_SETTINGS):
            seen.append((words, options))
            return real(where, *words, options=options, seconds=seconds, settings=settings)

        monkeypatch.setattr(keeping, "network", spy)
        held = keeping.holds(str(folder), branch, address)   # the runner's look before it continues or pushes
        every, said = keeping.push(str(folder), [branch], address)
        made = [options for words, options in seen if words and words[0] in {"ls-remote", "fetch", "push"}]
        return (every, said), held, made

    return of


def test_a_detached_runner_lands_its_branch_over_a_path_of_its_own(tmp_path, monkeypatch, pushed):
    """The bug's own line, end to end: a detached runner with no home, another process's `ssh` and askpass in its environment, a project
    whose own configuration and worktree's file name helpers a push must never run. Its `keeping.push` carries no setting of its caller and
    the branch lands, signed in by nothing — the account's line of nothing for the bare key stands where its helpers would — and no program
    the environment or the project named is run."""
    scoped, asked = _asked(tmp_path, "path")   # the account's helper for a host of these tests' naming, which a local address never dials
    found = _home_of(tmp_path, "path-account",   # the bare key holds the account's line of nothing, as this account's places have it
                       lines=["[credential]", "\thelper =", f'[credential "https://{OFF}"]', f"\thelper = {scoped}"])
    origin = _bare(tmp_path, "landed-path")
    folder, ran = _project(tmp_path, "path-push", origin=str(origin))
    work = _worktree_of_the_run(tmp_path, folder)
    _detached(tmp_path, monkeypatch, found)
    monkeypatch.chdir(work)   # the runner stands in the worktree of its run, where a run's writes stand
    handed = tmp_path / "HANDED-SSH-RAN"   # the program another process's `GIT_SSH_COMMAND` names, which no git of here dials
    _helper(tmp_path / "handed-over-ssh.sh", f"touch '{handed}'", "exit 255")
    (every, said), held, made = pushed(tmp_path, folder, str(origin))   # the address the run recorded at its start
    assert every, f"the branch did not land: {said}"
    assert _there(origin, "work"), "and the origin does not hold the run's branch"
    assert not held, "origin held nothing of the branch before the runner's line landed it"
    assert made, "the address the runner was told was dialled by no git of it"
    for options in made:
        assert "credential.helper=" in options, f"the account's line of nothing for the bare key does not stand there: {options}"
        assert SCOPED not in " ".join(options), f"and no other host's key is put on the line of a local push: {options}"
    assert not handed.exists(), f"the transport another process named was dialled: {said}"
    assert not asked.exists(), "and no helper for a host git never dialled was asked"
    assert not ran.exists(), "and nothing of the project's or the worktree's configuration ran"


def test_an_https_address_takes_the_accounts_helper_for_its_host_last(tmp_path, monkeypatch):
    """The settings a detached runner's push is given for an https address of a host of these tests' own naming, where the account's
    working authentication stands in the host's key and the bare key holds its line of nothing, as `gh auth` writes it: the bare key is
    reset first, the host's own key stands after it with the account's helper on it — where git reads the last answer it matches — and no
    other host's key is put on the line. Nothing of these tests dials the host of this address: the line and the read of the account's
    places it is built from are what is held here."""
    scoped, asked = _asked(tmp_path, "host")   # the account's working authentication for one host, as `gh auth` writes it
    found = _home_of(tmp_path, "host-account",   # the bare key's line of nothing
                       lines=["[credential]", "\thelper =", f'[credential "https://{OFF}"]', f"\thelper = {scoped}"])
    address = f"https://{OFF}/no-repository-here.git"   # a host of these tests' own naming, named and dialled by no git of them
    _detached(tmp_path, monkeypatch, found)
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"what the detached runner reads of its places answers with no helper for the host: {keeping._account_config(SCOPED)!r}"
    made = keeping._trusted(address)   # the line the runner's push is given, read as it reads it: no git of here dials
    line = " ".join(made)
    assert "credential.helper=" in made, f"the account's bare line of nothing does not stand there: {made}"
    assert f"{SCOPED}={scoped}" in made, f"the account's helper for the host does not stand there: {made}"
    assert line.index("credential.helper=") < line.index(SCOPED), \
        f"the host's key does not stand after the bare one, where git reads the last answer it matches: {made}"
    assert not asked.exists(), "and the line was built by no git that dialled the host of this address"


def test_a_push_reads_every_helper_key_the_account_names_and_not_the_bare_key_alone(tmp_path, monkeypatch):
    """The second half of the bug, as this account's places have it: the account's working authentication stands in the host's key alone
    (`credential.<scheme>://<host>.helper`, as `gh auth` writes it) while the bare `credential.helper` there is its line of nothing. The code
    before the fix read the bare key alone, with `--global --get-all` — which cannot tell an empty value from no line, and reads no XDG file of
    the scope — and on a detached process with no home answered nothing at all; a push of that account carried `credential.helper=` alone,
    reached the host with no helper, and what it printed was `fatal: could not read Username for 'https://github.com': terminal prompts
    disabled`. What is held here is the read and the line it builds: the account's helper for the host of the address stands on it, where the
    bare key alone would leave it off."""
    scoped, _marked = _asked(tmp_path, "host-only")   # the account's working authentication, in one key and no other
    found = _home_of(tmp_path, "host-only-account",   # the bare key's line of nothing, and nothing of the host's key in the home's file
                       lines=["[credential]", "\thelper ="])
    (found / ".config" / "git").mkdir(parents=True, exist_ok=True)
    (found / ".config" / "git" / "config").write_text(f'[credential "https://{OFF}"]\n\thelper = {scoped}\n', encoding="utf-8")   # the host's key stands in the XDG place alone
    _detached(tmp_path, monkeypatch, found)
    assert keeping._account_config("credential.helper") == [""], \
        f"the account's line of nothing reads as {keeping._account_config('credential.helper')!r}"
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"the host's key of the account's places reads as {keeping._account_config(SCOPED)!r}"
    words = keeping._helpers(f"https://{OFF}/nothing.git")   # the settings a push of this account is given, as they are made
    pairs = [(each.partition("=")[0], each.partition("=")[2]) for _c, each in zip(*[iter(words)] * 2, strict=True)]
    assert pairs == [("credential.helper", ""), (SCOPED, ""), (SCOPED, str(scoped))], \
        f"a push of this account carries no helper for its host: {pairs}"


def test_an_address_of_another_host_carries_no_other_hosts_helper(tmp_path, monkeypatch):
    """The host of the address answers for the key that is read, and for none other: where the account's working authentication stands
    under a host of these tests' naming, no line of it is put on the settings of a push to another host's address, and the bare key is
    reset there alone. What signs a push in is what the account stands where git dials, and nothing else is read or named."""
    scoped, asked = _asked(tmp_path, "other")   # the account's helper for one host of these tests' naming
    found = _home_of(tmp_path, "other-account",   # the bare key's line of nothing
                       lines=["[credential]", "\thelper =", f'[credential "https://{OFF}"]', f"\thelper = {scoped}"])
    _detached(tmp_path, monkeypatch, found)
    made = keeping._trusted("https://another.invalid/no-repository-here.git")   # another host of these tests' naming, dialled by none of them
    line = " ".join(made)
    assert SCOPED not in line, f"the helper of a host no address named here dials stands on the line: {made}"
    assert "credential.helper=" in made, f"the account's bare line of nothing does not stand there: {made}"
    assert not asked.exists(), "and the account's helper for another host was asked by no git of these tests"


def test_the_accounts_own_ssh_answers_for_an_ssh_address_and_none_elsewhere(tmp_path, monkeypatch):
    """The transport of a push, read from the account's places: where the account's own configuration names an ssh, it is what the detached
    runner reads and it stands on the line of an address that dials ssh alone — a local path and an https address are dialled by no ssh of
    anyone and carry no transport at all. Where the account names none, no line of ssh stands on any address, and git finds its plain one of
    its own accord; and what the process was started with as `GIT_SSH_COMMAND` is read by no part of the line (`_env`)."""
    scoped, asked = _asked(tmp_path, "transport")   # the account's working authentication for one host, as a person writes the host's key
    own = _ssh_of_the_account(tmp_path)   # the transport the account names in its own configuration, of this file's making
    found = _home_of(tmp_path, "transport-account",   # the bare key's line of nothing; the host these tests dial under its own key, as git matches it
                       lines=["[credential]", "\thelper =", f'[credential "ssh://{OFF}"]', f"\thelper = {scoped}", "[core]", f"\tsshCommand = {own}"])   # and the account's own transport
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # as the runner's environment: the home is nowhere in it
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setenv("GIT_SSH_COMMAND", "/another/process/ssh")   # what a process that is not the account left standing, which no read of here answers with
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # `poolhouse.home`, which is all that is left, names this folder
    monkeypatch.setattr(Path, "home", lambda: found)   # and what python names the account's home when the environment has none
    assert keeping._account_config("core.sshCommand") == [str(own)], \
        f"the ssh the account names is not what the detached runner reads: {keeping._account_config('core.sshCommand')!r}"
    assert keeping._env()["HOME"] == str(found), "and every git of here reads its places from the account's home"
    dialled = keeping._trusted(f"ssh://{OFF}/no-repository-here.git")   # an address that dials ssh: the account's own transport answers for it
    assert f"core.sshCommand={own}" in dialled, f"the ssh the account names is not the one it dials an ssh address with: {dialled}"
    assert f"{HOST}={scoped}" in dialled, f"the account's helper for the host it dials does not stand on the line: {dialled}"
    assert "credential.helper=" in dialled, f"the account's bare line of nothing does not stand there: {dialled}"
    for address in (f"https://{OFF}/no-repository-here.git", "/a/path/of/the/test/own.git"):   # transports no ssh of anyone dials
        for each in keeping._trusted(address):
            assert "core.sshCommand" not in each, f"the account's ssh stands on the line of {address}, which dials none: {each}"
    assert not asked.exists(), "and no line of settings was built by a git that dialled the host of these tests"


def test_a_detached_push_to_an_ssh_address_of_a_port_carries_nothing_the_line_names(tmp_path, monkeypatch, pushed):
    """The card runner's other origin shape: an `ssh://` address of a port, as a self-hosted server's is (`ssh://git@host:7999/p.git`). Git of
    this machine dials ssh in the `simple` variant alone — the `ssh` variant that carried a port is gone (2.50), `core.sshVariant` is a key it
    reads nowhere, and `GIT_SSH_VARIANT` of the environment is one `network` takes out of its reach — so an address of a port is refused
    before any transport is asked: `fatal: ssh variant 'simple' does not support setting port`. What these tests hold is the shape of the
    line and what the line makes of such an address: the account's own transport and the account's own helper for the host of the address —
    the port is no part of the host git matches the helper key by — stand behind their own resets, no `--receive-pack` stands on the line,
    and the branch is kept to the local one with git's own words for the port, which is all a runner of this machine can do with such an
    address; the reason it says is git's, not one the line lost."""
    scoped, asked = _asked(tmp_path, "port")   # the account's helper for the host of the address, which git never asks over ssh
    own = _ssh_of_the_account(tmp_path)   # the transport the account names, of these tests' own making
    found = _home_of(tmp_path, "port-account",   # the host as git spells its key: the port drops away from it
                       lines=["[credential]", "\thelper =", f'[credential "ssh://{OFF}"]', f"\thelper = {scoped}", "[core]", f"\tsshCommand = {own}"])
    origin = _bare(tmp_path, "landed-ssh-port")
    address = f"ssh://{OFF}:2222{origin}"   # a host of these tests' naming and a port of their own, which no git of this machine dials
    folder, ran = _project(tmp_path, "port-push", origin=address)
    work = _worktree_of_the_run(tmp_path, folder)   # what a run leaves the repository holding, which the line must read none of
    _detached(tmp_path, monkeypatch, found)
    monkeypatch.chdir(work)   # the runner stands in the worktree of its run, where a run's writes stand
    (every, said), held, made = pushed(tmp_path, folder, address)
    assert not every, f"an address of a port landed over ssh of the `simple` variant, which git itself refuses: {said}"
    assert "ssh variant" in said and "port" in said, f"the branch was not kept for the reason git gives of the port: {said}"
    assert not held, "and origin holds nothing of the branch before or after the line's look"
    assert not _there(origin, "work"), "and the branch stayed where the runner's line keeps it: the local one"
    assert made, "the address the runner was told was answered by no line of settings"
    for options in made:
        line = " ".join(options)
        assert f"core.sshCommand={own}" in options, f"the ssh the account names is not the one it dials the address with: {options}"
        assert f"{HOST}={scoped}" in options, f"the account's helper for the host of the address does not stand on the line: {options}"
        assert "credential.helper=" in options, f"and the account's bare line of nothing does not stand there: {options}"
        assert line.index("credential.helper=") < line.index(HOST), \
            f"the host's key does not stand after the bare one, where git reads the last answer it matches: {options}"
        assert "--receive-pack" not in line, f"the push names a receive-pack of its own, where none of the account's places stands one: {options}"
    assert not asked.exists(), "and a push over ssh asked no helper of any host"
    assert not ran.exists(), "and nothing of the project's or the worktree's configuration ran"


def test_a_detached_push_over_ssh_carries_nothing_the_environment_named(tmp_path, monkeypatch, pushed):
    """The line a detached runner's push over ssh is given where the account names no ssh of its own and the process was started with
    another's: no transport stands on it — git finds its plain one of its own accord, and `network` takes what stands in the environment
    out of its reach (`_env`) — and the account's helper for the host it dials answers last, after its own reset. What the plain ssh makes
    of an address of a host of these tests' own naming is what the branch is kept to the local one for, and the transport the environment
    named dials nothing."""
    scoped, marked = _asked(tmp_path, "carried")   # the account's working authentication for one host, as a person writes the host's key
    found = _home_of(tmp_path, "carried-account",   # the host's key holds the account's helper, as a person writes it
                       lines=["[credential]", "\thelper =", f'[credential "ssh://{OFF}"]', f"\thelper = {scoped}"])
    origin = _bare(tmp_path, "carried-ssh")
    address = f"ssh://{OFF}{origin}"   # a host of these tests' own naming, which no plain ssh of this machine reaches
    folder, ran = _project(tmp_path, "carried-push", origin=address)
    work = _worktree_of_the_run(tmp_path, folder)
    _detached(tmp_path, monkeypatch, found)
    monkeypatch.chdir(work)   # the runner stands in the worktree of its run, where a run's writes stand
    handed = tmp_path / "HANDED-SSH-RAN"
    _helper(tmp_path / "handed-over-ssh.sh", f"touch '{handed}'", "echo ok")   # a transport that would answer for any host, and must not stand
    (every, said), _held, made = pushed(tmp_path, folder, address)
    assert made, "the address the runner was told was answered by no line of settings"
    for options in made:
        line = " ".join(options)
        assert "core.sshCommand" not in line, f"an ssh the account never named stands on the line it dials with: {options}"
        assert str(handed) not in line and "/another/process" not in line, f"what the environment named stands on the line: {options}"
        assert f"{HOST}={scoped}" in options, f"the runner's push carries no helper for the host it dials: {options}"
        assert "credential.helper=" in options, f"and the account's bare line of nothing does not stand there: {options}"
        assert line.index("credential.helper=") < line.index(HOST), \
            f"the host's key does not stand after the bare one, where git reads the last answer it matches: {options}"
    assert not every, f"an address no plain ssh reaches does not land: {said}"
    assert not handed.exists(), f"the transport another process named was dialled: {said}"
    assert not marked.exists(), "and the account's helper for the host it dials was never asked"
    assert not _there(origin, "work"), "and nothing landed at the origin of these tests' naming"
    assert not ran.exists(), "and nothing of the project's or the worktree's configuration ran"
