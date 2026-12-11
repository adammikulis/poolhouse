"""The account's places, read where a detached runner stands: a repository under it, and its own configuration written into.

A card runner's git reads its global configuration where ``HOME`` stands — where the account's helper for the host of the origin stands — and
the folder a runner stands in can be a repository a run wrote into, a worktree's own configuration file (`extensions.worktreeConfig`) among
them, which every git that runs there reads before the account's and refuses to read at all when it names no place to extend its own from. And
an account's global configuration is not one file: git weighs the home's file and the XDG place (`$HOME/.config/git/config`, named elsewhere by
``XDG_CONFIG_HOME``) together as the one scope. What signs a push in and the ssh it dials are therefore read of the account's home and every
file of its scope, from no repository — never with `--file` of one file, never with `--get-all` that cannot tell an empty value from no line,
and never of the repository being pushed. These tests hold that read of `keeping._account_config` — the settings the runner's `keeping.push`,
`holds` and `fetch` are built from — against a temporary HOME of the test's writing, named to git by its own place for the file
(`GIT_CONFIG_GLOBAL`) and by the environment's home, so the read is held wherever its process is started: no credential of any account is
read, named or given to anything, and no host but a name of the test's making is ever spelled."""

from __future__ import annotations

from pathlib import Path

from poolhouse import keeping

OFF = "off.invalid"   # a host of this file's own naming, named in a key and dialled by no git of it
SCOPED = f"credential.https://{OFF}.helper"   # the key an account's working authentication for one host stands in, as its sign-in helper writes it


def _home_of(tmp_path: Path, monkeypatch, name: str, *, body: str = "", xdg: str = "") -> Path:
    """A temporary HOME whose global git configuration is ``body``, its XDG place's file ``xdg`` where one is given, named to git by its own
    places (`GIT_CONFIG_GLOBAL`, `XDG_CONFIG_HOME`) and stood as the environment's home: the read of the account's scope answers of these
    files alone, wherever this test process itself runs. Returns the folder."""
    folder = tmp_path / name
    (folder / ".config" / "git").mkdir(parents=True, exist_ok=True)
    (folder / ".gitconfig").write_text(body + "\n", encoding="utf-8")
    if xdg:
        (folder / ".config" / "git" / "config").write_text(xdg + "\n", encoding="utf-8")
    for each in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(each, str(folder))
    for each, value in (("XDG_CONFIG_HOME", str(folder / ".config")),   # git weighs the home's file and the XDG place, as the machine the runner stands on has them
                        ("GIT_CONFIG_SYSTEM", "/dev/null"), ("POOLHOUSE_HOME", str(folder / ".poolhouse"))):   # and `poolhouse.home` finds only this file's places
        monkeypatch.setenv(each, value)
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)   # found through the home alone, as the runner's machine has it
    monkeypatch.delenv("GIT_CONFIG", raising=False)
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: folder)   # and the home `keeping` falls back to is this file's folder
    monkeypatch.setattr(Path, "home", lambda: folder)   # and what python names the account's home when the environment names none
    return folder


def _scoped(helper: Path) -> str:
    """The section of a global git configuration that sets the helper of ``OFF`` to ``helper``, as the account's sign-in helper writes it."""
    return f'[credential "https://{OFF}"]\n\thelper = {helper}'


def _repository(tmp_path: Path, name: str) -> Path:
    """A folder that answers for the common directory of a repository to git, holding both of its configuration files as a run of a linked
    worktree leaves them: `extensions.worktreeConfig = true`, the repository's own helper, and the worktree's own file after it."""
    folder = tmp_path / name
    folder.mkdir()
    (folder / "config").write_text('[extensions]\n\tworktreeConfig = true\n[credential]\n\thelper = /the/project/helper\n'
                                   '[credential "https://named-in-a-test.invalid"]\n\thelper = /the/project/helper\n', encoding="utf-8")
    (folder / "config.worktree").write_text("[credential]\n\thelper = /the/worktrees/own/helper\n", encoding="utf-8")
    (folder / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")   # what answers for the common directory of a repository
    (folder / "objects").mkdir()
    (folder / "refs").mkdir()
    return folder


def test_the_accounts_helper_for_the_host_is_read_from_the_accounts_home_alone(tmp_path, monkeypatch):
    """The root cause, read as the runner's machine holds it: a detached process reads the helper the account stands under the host of the
    address in its global configuration — where the code before the fix started its git with the environment as the process was handed it and no
    home git can read stood in it, and a git of no home reads no global configuration of the account at all, so the push carried no helper for
    any host and what it printed was `fatal: could not read Username for 'https://github.com': terminal prompts disabled`. The read is asked of
    the account's home (`_account_home`), and git finds its places there; the environment of the git it asks with is what stands between the
    detached process and its answer, which is why the read is asked of the account's home and started with one put back."""
    scoped = tmp_path / "account-scoped.sh"   # named, never run: nothing of it is asked here
    _home_of(tmp_path, monkeypatch, "detached-account", body=_scoped(scoped))
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "XDG_CONFIG_HOME"):   # the environment as the host started the runner: no home, no XDG place, no file named by path
        monkeypatch.delenv(each, raising=False)
    assert keeping._account_home() == str(tmp_path / "detached-account"), "the home the read runs from is the account's, found without the environment"
    assert keeping._env()["HOME"] == str(tmp_path / "detached-account"), "and every git of here is started with it"
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"a detached process reads no helper for the host the account named one under: {keeping._account_config(SCOPED)!r}"


def test_the_accounts_configuration_is_read_where_no_run_wrote_a_worktrees_own(tmp_path, monkeypatch):
    """A detached runner's current folder can be a repository, and one a run wrote into: `extensions.worktreeConfig = true` makes every git
    that runs there read the worktree's own configuration (`config.worktree`) before the account's. The read is asked of the account's home,
    never of the repository, so neither the worktree's helper nor the repository's own stands between the account and its configuration."""
    scoped = tmp_path / "account-scoped.sh"   # named, never run: nothing of it is asked here
    _home_of(tmp_path, monkeypatch, "worktree-account", body=_scoped(scoped))
    monkeypatch.chdir(_repository(tmp_path, "run-wrote-here"))   # the git of the read runs where the runner stands: a repository with a worktree's own configuration
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"a repository that holds a worktree's own configuration loses the account's helper: {keeping._account_config(SCOPED)!r}"


def test_a_detached_runner_reads_the_accounts_places_through_the_home_it_names(tmp_path, monkeypatch):
    """The read of the account's places, as a detached runner starts it: the environment names no home, and `HOME` stands nowhere in it, so the
    account's places are found by the home the process itself names (`_account_home`, which falls back to `poolhouse.home`) and put back for
    every git of here (`_env`). Where the code before the fix ran its git with the environment as the process was handed it, git read no global
    configuration at all — the account's helper for the host of the address answered nothing, and the push of a finished branch reached the
    host unsigned and printed the runner's line. The home the runner names is what the account's places are read from, and it is the home every
    git of here is started with. The XDG place of that home is weighed with it, and named with it where the environment stands none (`_env`): a
    person whose global lines stand in `$HOME/.config/git/config` alone (a dotfiles repository, a moved `$HOME`) is read from there, as the
    runner's own machine has it."""
    scoped = tmp_path / "accounts-own.sh"   # named, never run: nothing of it is asked here
    found = _home_of(tmp_path, monkeypatch, "named-account", body=_scoped(scoped))
    for each in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_SSH_COMMAND", "GIT_ASKPASS",
                 "SSH_ASKPASS", "SSH_ASKPASS_COMMAND", "SSH_ASKPASS_REQUIRE", "SSH_TTY", "XDG_CONFIG_HOME"):   # the environment as the host started the runner: no home, no XDG place, no transport, no askpass
        monkeypatch.delenv(each, raising=False)
    monkeypatch.setattr(keeping.home, "user_home", lambda: found)   # `poolhouse.home`, which is all that is left, names this folder
    monkeypatch.setattr(Path, "home", lambda: found)   # and what python names the account's home when the environment names none
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"of a process that names no home the account's places answer: {keeping._account_config(SCOPED)!r}"
    assert keeping._helpers(f"https://{OFF}/nothing.git") == ("-c", "credential.helper=", "-c", f"{SCOPED}=", "-c", f"{SCOPED}={scoped}"), \
        f"a push of a detached runner carries {keeping._helpers(f'https://{OFF}/nothing.git')!r}"
    made = keeping._env()   # and every git of here is started with the account's home put back, which is what makes the places above readable at all
    assert made["HOME"] == str(found), f"git is started with {made['HOME']!r} as its home, not the account's"
    assert keeping._account_home() == str(found), "and the home the read runs from is the account's own"
    xdg = tmp_path / "xdg-only-account"   # the XDG place of a home the environment names nowhere, and no line in the home's file
    (xdg / ".config" / "git").mkdir(parents=True)
    (xdg / ".gitconfig").write_text("\n", encoding="utf-8")
    (xdg / ".config" / "git" / "config").write_text(f'[credential "https://{OFF}"]\n\thelper = {scoped}\n', encoding="utf-8")
    monkeypatch.setattr(keeping.home, "user_home", lambda: xdg)   # and now the account's home is the one whose lines stand in its XDG place
    monkeypatch.setattr(Path, "home", lambda: xdg)
    assert keeping._env()["XDG_CONFIG_HOME"] == str(xdg / ".config"), \
        f"of a detached runner no XDG place of the home is named: {keeping._env()['XDG_CONFIG_HOME']!r}"
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"of a detached runner the XDG place of the home answers: {keeping._account_config(SCOPED)!r}"
def test_an_account_whose_lines_stand_in_the_xdg_place_alone_is_read_from_there(tmp_path, monkeypatch):
    """An account's global scope is more than one file, and it is read whole: git weighs the home's file and the XDG place together, and where
    a read names git one file of the scope (`--file`, or `GIT_CONFIG_GLOBAL` of the environment), the other place is answered nothing — the
    person whose lines stand in the XDG place alone (a dotfiles repository, a moved `$HOME`, which make it common) is signed in by no helper at
    all, which is the runner's line printed again. The read is asked of the account's home with no file named, so every place git finds there
    is weighed (`_env`), and the answer keeps the scope's own order: the home's file first, the XDG place's after, which is the order git
    weighs a key's values in and the last of which is what it answers with."""
    scoped = tmp_path / "xdg-scoped.sh"   # named, never run: nothing of it is asked here
    _home_of(tmp_path, monkeypatch, "xdg-account",
             body="[credential]\n\thelper = the-home-own.sh\n",
             xdg=_scoped(scoped))   # the host's key stands in the XDG place alone
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"the account's line of the XDG place reads as {keeping._account_config(SCOPED)!r}"
    assert keeping._account_config("credential.helper") == ["the-home-own.sh"], "and the home's file is read as it stands, in its own place"
    assert keeping._env().get("GIT_CONFIG_GLOBAL") is None, \
        f"the read names git a file of the account's places of its own: {keeping._env()!r}"
    assert "GIT_CONFIG_GLOBAL" not in keeping._env(), "no path of the machine's stands between the account and its places"


def test_the_read_of_the_accounts_places_carries_no_record_of_the_call_that_asks(tmp_path, monkeypatch):
    """What the detached runner's read of the account's places stands among: every `-c` setting of a call is a record of git's own `command`
    scope in the answer of `config --list --show-scope`, and the read of the account's places asks it of `network`, which runs git with the two
    settings of `NETWORK_SETTINGS` — no hook of the repository, no monitor — standing on its line. Where the read is asked with those settings
    standing, the answer carries the records of `command` after the account's own, and a read that weighs the value of a scope by the record
    that names the key before it reads the account's line as another scope's or as none, so the helper the account stands for the host answers
    as nothing and the push is signed in by no one. The read is asked with `settings` of none, and the scope's records are the account's alone."""
    scoped = tmp_path / "accounts-own.sh"   # named, never run: nothing of it is asked here
    own = tmp_path / "accounts-own-ssh.sh"   # the transport the account names in its own configuration, of this file's making
    _home_of(tmp_path, monkeypatch, "command-scope-account",
             body=_scoped(scoped) + f"\n[core]\n\tsshCommand = {own}")   # the host's key and the account's transport, in one file
    assert "command" not in keeping._global_records(), \
        f"the settings of the read itself stand among the account's places: {keeping._global_records()}"
    assert keeping._account_config(SCOPED) == [str(scoped)], \
        f"a scope of the call reads as the account's: {keeping._account_config(SCOPED)!r}"
    assert keeping._account_config("core.sshCommand") == [str(own)], \
        f"the account's transport reads as {keeping._account_config('core.sshCommand')!r}"


def test_an_account_whose_helper_for_one_host_stands_in_its_own_section_is_read_from_there(tmp_path, monkeypatch):
    """The shape this machine's own account stands, which is the shape the runner's repeated failure is about: the helper for one host is
    written in a section of its own (`[credential "https://github.com"]`), the general `[credential]` section holds no line of it at all, and
    the host's own section stands a line of nothing before the line that names the program — the way a sign-in helper turns off whatever came
    before it and answers last with its own. Git prints such lines under the key the host makes, twice over, and reads the answer's names in
    lowercase: `core.sshCommand` of the account's file comes back as the record of `core.sshcommand`, and a read that met the answer case for
    case answered the account's own transport with nothing, which left a push over ssh dialling git's plain `ssh` while the account named its
    program. The key is met as git writes its answer, and the value comes back as the account's line gives it."""
    scoped = tmp_path / "accounts-own.sh"   # named, never run: nothing of it is asked here
    own = tmp_path / "accounts-own-ssh.sh"   # the transport the account names in its own configuration, of this file's making
    _home_of(tmp_path, monkeypatch, "host-section-account",
             body=f'[credential "https://{OFF}"]\n\thelper =\n\thelper = {scoped}\n[core]\n\tsshCommand = {own}')   # the line of nothing, then the program, as the sign-in helper writes them
    assert keeping._account_config(SCOPED) == ["", str(scoped)], \
        f"the account's host-keyed lines read as {keeping._account_config(SCOPED)!r}"
    assert keeping._account_config("core.sshCommand") == [str(own)], \
        f"the name of a key as git writes its answer is what the read meets: {keeping._account_config('core.sshCommand')!r}"
    assert keeping._helpers(f"https://{OFF}/nothing.git") == (
        "-c", "credential.helper=", "-c", f"{SCOPED}=", "-c", f"{SCOPED}={scoped}"), \
        f"a push of this account carries {keeping._helpers(f'https://{OFF}/nothing.git')!r}"
    assert f"core.sshCommand={own}" in keeping._transport(f"ssh://git@{OFF}/nothing.git"), \
        f"a push over ssh dials none of the account's own: {keeping._transport(f'ssh://git@{OFF}/nothing.git')!r}"
