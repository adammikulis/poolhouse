"""What keeps the work of a run that ended: the push of its branch to origin, and the words that tell the next run of the job what the run before
did. The branch and its worktree are the run's (`agent_task_tree`); nothing here knows a run, only a folder, branch names and what happened.

The push never runs what the repository's own configuration says: the project's `.git/config` is shared with every worktree, so a run that
writes it (it works with the account's whole reach) could name a program there as a remote's `receivepack`, a `credential.helper`, a
`core.sshCommand` or a `core.askPass`. The branch is pushed from a bare repository of its own that holds no configuration and reads the project's
objects as alternates; the address is the one recorded when the run started (`origin_of`, the remote's entries read as text before the run
could write them), only a plain address is used, the helpers that sign in are the account's own (its global configuration), never the
project's, and the ssh a push dials is the account's too (`_transport`, which reads `core.sshCommand` from the account's places alone), while
what another process left in the environment as `GIT_SSH_COMMAND` is kept from it (`_env`).
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

from poolhouse import branches, home
from poolhouse.workspace import nudge_fence

__all__ = ["HOLDS_S", "MARK", "PUSH_S", "fetch", "holds", "network", "note", "origin_of", "push"]

PUSH_S = 120
"""The seconds a push of a branch to origin may take before it is given up on and the branch stays on the machine, said so."""
HOLDS_S = 10
"""The seconds a look at whether origin holds a branch may take: it is asked where a runner would wait for it, so a hanging origin costs this and no more."""
MARK = "\n\nThis run continues the work of "
"""Where the words of a note begin in a brief: a run that continues a run that continued takes the brief before it, so the notes do not pile up."""
SHOWN = 3000
"""The characters of a diff stat, a test run or the reason a run ended that a note quotes; the rest is in the branch and the run's record."""
PROTOCOLS = "file:https:ssh:git"
"""The only transports a push may use: `ext::` and the like start programs the address names."""
ADDRESS = re.compile(r"(?:https://|ssh://|git://)[^\s\"'`$;&|<>]+|[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*:[^\s\"'`$;&|<>]+|/[^\"'`$;&|<>\n]+")
"""What an address looks like that a push may use: a URL of a transport in `PROTOCOLS`, an `user@host:path` or an absolute path."""
REJECTION = re.compile(r"^(?:!|error:|fatal:|remote: (?:error|fatal)|remote: [A-Z]+\d+:|.*rejected|.*denied|.*Permission)", re.I)
"""The lines of what git printed that say why a push failed (a `warning:` line is not one)."""


def _env() -> dict[str, str]:
    """The environment every git of here runs with: the account's home put back where the process was started with no home git can read
    (`_account_home`), asked nothing (`GIT_TERMINAL_PROMPT=0`), on no transport but the ones of here (`PROTOCOLS`), and with nothing of another
    process left standing for git to read: `GIT_SSH_COMMAND` and `GIT_PROXY_COMMAND` are taken out altogether — git reads an empty one of them
    as the transport of none, which dials nothing — the askpass variables and the terminal a login shell names stand empty, and
    `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_SYSTEM` are taken out with them, for git reads a file the environment names by path in place of the
    account's places, which are the files git finds where `HOME` stands. Where the environment names no home, `XDG_CONFIG_HOME` of the home put
    back is named with it, so an account whose lines stand in the XDG place alone is read from there too (`_account_home`). A git of no home
    reads no global configuration of the account at all, and that is the runner's `fatal: could not read Username for 'https://github.com':
    terminal prompts disabled` — its push carries no helper for the host, while a shell of the account goes through on the helper its home
    stands."""
    made = {**os.environ, "HOME": _account_home(), "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": PROTOCOLS,
            "GIT_ASKPASS": "", "SSH_ASKPASS": "", "SSH_ASKPASS_COMMAND": "", "SSH_ASKPASS_REQUIRE": "", "SSH_TTY": ""}
    for name in ("GIT_SSH_COMMAND", "GIT_PROXY_COMMAND"):   # git reads an empty one of these as the transport of none, and dials nothing
        made.pop(name, None)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):   # a file the environment names by path stands in place of the account's, so the
        made.pop(name, None)   # read of the account's places would answer what another process named, not what the account stands by
    if not (os.environ.get("HOME") or os.environ.get("USERPROFILE")):   # the home the environment names nowhere: git finds one file of the
        made["XDG_CONFIG_HOME"] = str(Path(made["HOME"]) / ".config")   # global scope there, and the XDG place of the home put back stands
                                                                        # nowhere of its own until it is named
    return made


def _account_home() -> str:
    """The home git reads its global configuration from: the environment's ``HOME`` as git itself reads it, else ``USERPROFILE`` (what git for
    Windows reads), else the account's home as `poolhouse.home` names it. A detached process of the host can be started with ``HOME`` empty or
    gone, which leaves git reading no global configuration — no helper for any address — and the push of a finished branch sign in to nobody."""
    return os.environ.get("HOME") or os.environ.get("USERPROFILE") or str(home.user_home())


NETWORK_SETTINGS = ("core.hooksPath=" + os.devnull, "core.fsmonitor=false")
"""The `-c` settings every `network` of here runs git with: no hook of the repository is read, and no filesystem monitor of any of them is
asked about the folder. A caller that asks git itself what its configuration says (`_global_records`) gives `settings=()` of its own — each of
these is a record of git's `command` scope in the answer of `config --list --show-scope`, and the answer the read weighs is the account's
scopes with nothing of the call that asked for them — which is why the name stands here for the callers of both."""


def network(folder: str, *words: str, options: tuple[str, ...] = (), seconds: float | None = None,
            settings: tuple[str, ...] = NETWORK_SETTINGS) -> tuple[int, str]:   # a caller that asks the configuration itself gives none
    """``git`` ``words`` in ``folder`` as this account runs git — with its home as the account's, whether or not the process was started with
    one (`_account_home`), and on no transport, proxy or askpass another process left in the environment (`_env`) — asked nothing, with no
    hook of the repository and no program a configuration names for these, ended after ``seconds``; its exit status and what it printed. The
    `-c` settings it runs with are ``settings``, and a caller that asks the configuration itself gives none, for a `-c` is a record of git's own
    `command` scope in the answer of `config --list`, and the read of the account's places (`_global_records`) holds the account's scopes and
    nothing of the call that asked. More settings of the same call go in ``options``, which stand after them and before the command. A hook is
    turned off by the place of none (`os.devnull`), which names no repository's and no account's, and no monitor of any scope is asked."""
    argv = ["git", *(word for setting in settings for word in ("-c", setting)), *options, "-C", folder, *words]
    try:
        with tempfile.TemporaryFile() as printed:   # a file, not a pipe: a program git started that outlives it (a hung ssh) holds nothing open that is waited for
            done = subprocess.run(argv, stdout=printed, stderr=subprocess.STDOUT, timeout=PUSH_S if seconds is None else seconds, check=False,
                                  stdin=subprocess.DEVNULL, env=_env(), cwd=folder or None)   # run in ``folder``, never in a repository's own directory by accident
            printed.seek(0)
            return done.returncode, printed.read().decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as why:
        return 1, str(why)


def _host(where: str) -> str:
    """The host of an address as its scheme and host only (``user@``, the port and the path are dropped); empty for a local path, whose push
    needs no helper for any host. The one key git itself matches (`credential.<scheme>://<host>.helper`). A bare `git@host:path` dials ssh, so
    it reads as one; and a scheme `PROTOCOLS` does not allow starts a program the address names rather than dialling a host."""
    scheme, _, _ = where.partition("://")
    if "//" not in where and "@" in scheme and ":" in scheme:   # scp-style `git@host:path`: the transport is ssh, and the path follows the colon
        return f"ssh://{scheme.rpartition('@')[-1].partition(':')[0]}"
    if "//" not in where:   # a local path, whose push needs no helper for any host
        return ""
    found = urlsplit(where)
    return f"{found.scheme}://{found.hostname}" if found.hostname and found.scheme in PROTOCOLS.split(":") else ""


def _helpers(where: str) -> tuple[str, ...]:
    """The `-c` settings that carry the credential helpers the account's own configuration names, each key reset before its values are put
    back: the bare `credential.helper` first, and for an address with a host the one key of that host (`credential.<scheme>://<host>.helper`,
    the key git itself matches and, since a `-c` value stands after the configuration's and git uses the last of them, the one that answers for
    the address it dials). No other host's key is read and none is put on the command line: what signs a push in is what the account stands
    there, nothing else. Of the account's own values, only those that stand after its last line of nothing (`key =`) are put back — how git
    weighs a key's values is held by `test_the_helpers_a_push_carries_the_accounts_own_values_weighed_as_git_weighs_them` in
    `tests/test_keeping_off_bare_helper.py`. A helper the account does not name is none, and the push is asked nothing (`GIT_TERMINAL_PROMPT=0`)."""
    keys = ["credential.helper"]   # the bare one first, for every address, local ones included
    if host := _host(where):   # then the host's own key, whose value git reads last and uses: the account's helper for this one host
        keys.append(f"credential.{host}.helper")   # a local path has no host and needs no helper for one
    words: list[str] = []
    for key in keys:   # the bare key first, then the host's own: git reads the last value it matches, so the host's helper answers for it
        words += ["-c", f"{key}="]   # each key is reset: no helper from anywhere the account did not name survives the push
        # git weighs a key's values in its configuration's order, and every one of them acts: a `helper =` of nothing is how an account turns
        # the helpers before that line off, and one after it turns a helper back on. So the account's own list is weighed as git would weigh
        # it — a value of nothing cuts the list to nothing, and every helper after it stands again — and only what stands last is put back.
        # Carrying every value in order instead gives an account that switched a helper off and another on again (`helper =`, then
        # `helper = X`) a command line that stands the switched-off program and the value of nothing between the key's reset and `X`, and git
        # asks the helpers in the order it is given them. A line of nothing with no helper after it puts nothing back, and the key stays reset.
        standing = list(_account_config(key))   # the account's own values, in git's order
        turned = max((each for each, value in enumerate(standing) if not value.strip()), default=-1)   # the account's last line of nothing
        words += [word for each in standing[turned + 1:] for word in ("-c", f"{key}={each}")]
    return tuple(words)


def _global_records() -> list[str]:
    """The whole answer of `git config --list --show-scope -z`, split into its records: git prints the record of a value after the record of
    the scope it stands in — `global`, `local`, `system`, `command` — and each value is one record of `key`, a newline, then its value or
    nothing where the configuration's line gives none. Asked of the account's home (`_account_home`), which git finds even for a process started
    without one and which is no repository's folder: the current folder of a detached runner can be a repository a run wrote its own
    configuration into, which every git that runs there reads before the account's. Only the records the answer marks `global` are ever read
    from it (`_account_config`), so no value of a repository's scope — its own file or a worktree's own (`extensions.worktreeConfig`), which
    git reads from the folder it runs in — stands among the account's."""
    code, found = network(_account_home(), "config", "--list", "--show-scope", "-z",   # no `-c` setting of the read itself stands among the
                          settings=())   # account's places: each is a record of git's `command` scope, and the account's scopes alone are read
    return [] if code else found.split("\0")   # git prints each record whole and ends every one with NUL, the record's last byte: no empty record is made


def _account_config(key: str) -> list[str]:
    """Every value the account's global configuration gives ``key``, in git's order (empty when it names none) — every file of the global scope
    weighed together, the home's file first and the XDG place's after, as git reads the answer. Asked as `--list --show-scope -z` of the
    account's home and read whole of each record marked `global`, never as `--get-all`: `--get-all` cannot tell an account's line of nothing
    (`credential.helper =`, which turns its bare helper off) from no line at all, and `--global --get-all` reads `$HOME/.gitconfig` alone,
    answering nothing of a key the XDG place names there — a person whose global lines stand in `$HOME/.config/git/config` or
    `$XDG_CONFIG_HOME/git/config` alone is read from there. No repository's scope is ever among them (`_global_records` says how the answer is
    weighed and why the read is asked of the home). A record is read whole — the key, a newline, then what the line gives as its value: git
    prints no value that stands on a line of its own, so a scope of none answers the empty list, never the next scope's record. The name is met
    as git writes it, folded to lowercase, and the value kept as the line gives it."""
    lines = _global_records()
    wanted = f"{key.casefold()}\n"   # the name as git writes it, with the newline that ends it: a record whose name is not it names nothing of
    return [each[len(wanted):] for place, each in enumerate(lines)   # this key, while the value is kept as the line gave it, for a host's key
            if each.startswith(wanted) and place and lines[place - 1] == "global"]   # and a program's path are read by what stands there





def _transport(where: str) -> tuple[str, ...]:
    """The account's own transport for an address that dials ssh: `core.sshCommand` carried as `-c core.sshCommand=` when the account names one
    in its own configuration, which git reads case-folded. An address that dials no ssh, and a local path of no transport at all, answer
    nothing — git's own ssh stands for them, and no setting of it belongs on the push. What the process was started with as `GIT_SSH_COMMAND` is
    taken out of the environment by `_env`, which is why nothing else here needs say it away."""
    ssh = _account_config("core.sshCommand")   # the account's places alone: no repository's configuration is read here
    settings = ["credential.interactive=never", "core.askPass=", "core.gitProxy="]
    if _host(where).startswith("ssh://") and ssh:   # git's key goes by the host alone
        settings.append(f"core.sshCommand={ssh[-1]}")   # the account's ssh, and nothing of the environment after it
    return tuple(word for setting in settings for word in ("-c", setting))


def _trusted(where: str) -> tuple[str, ...]:
    """What a push signs in with: the account's own transport, and its own helpers for the address ``where``, each key reset before its values
    are put back — the account's, read from where the account's own authentication stands, never the project's, which a run could have written,
    and never what another process left in the environment (`_env`). The transport of the environment is not handed after them either: where the
    account named no ssh of its own, git dials its plain one, and what stands in the process was started with dials nothing here."""
    return _transport(where) + _helpers(where)


def origin_of(folder: str) -> str:
    """Where origin is, read as text from the configuration of the repository at ``folder`` (never run): the push address, else the address; empty
    when it has no origin or what it names is no plain address. Asked once, when a run starts and nothing of it has run yet: what a run writes
    into the shared configuration later is never believed (`push` is told the address it was recorded as)."""
    code, common = network(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    for key in (f"remote.{branches.REMOTE}.pushurl", f"remote.{branches.REMOTE}.url") if not code else ():
        code, found = network(common, "config", "--file", str(Path(common) / "config"), "--get", key)
        if not code and found.strip():
            first = found.strip().splitlines()[0]
            return first if ADDRESS.fullmatch(first) else ""
    return ""


def _reason(printed: str) -> str:
    """Why a push failed, as git said it: the line that says so, never a `warning:` before it."""
    lines = [each.strip() for each in printed.splitlines() if each.strip() and not each.lower().startswith(("warning:", "hint:"))]
    return next((each for each in lines if REJECTION.search(each)), lines[-1] if lines else "no reason given")[:200]


@contextlib.contextmanager
def _clean(folder: str, where: str) -> Iterator[tuple[str, str]]:
    """``(bare repository, common git directory)`` to talk to ``where`` from: a bare repository with no configuration, which reads the project's
    objects as its alternates; ``("", "")`` where ``where`` is empty or is no plain address."""
    code, common = network(folder, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if code or not where or not ADDRESS.fullmatch(where):
        yield "", ""
        return
    with tempfile.TemporaryDirectory(prefix="poolhouse-push-") as held:
        bare = str(Path(held) / "push.git")
        network(held, "init", "--quiet", "--bare", bare)
        (Path(bare) / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (Path(bare) / "objects" / "info" / "alternates").write_text(str(Path(common) / "objects") + "\n", encoding="utf-8")
        yield bare, common


def holds(folder: str, branch: str, where: str, *, seconds: float | None = None) -> bool:
    """Whether the origin ``where`` holds the branch ``branch``, asked from a bare repository with no configuration for at most ``seconds``."""
    with _clean(folder, where) as (bare, _common):
        return bool(bare) and not network(bare, "ls-remote", "--exit-code", where, f"refs/heads/{branch}",
                                          options=_trusted(where), seconds=HOLDS_S if seconds is None else seconds)[0]


def fetch(folder: str, branch: str, where: str) -> tuple[bool, str]:
    """Bring the branch ``branch`` from the origin ``where`` into the repository at ``folder`` as a branch of that name it does not hold yet (never
    over one it holds); whether it came, and why not. The objects come as packs copied from the bare repository, so no configuration of the
    project (an `insteadOf`, a helper) is part of the fetch."""
    with _clean(folder, where) as (bare, common):
        if not bare:
            return False, f"this project has no plain remote {branches.REMOTE} recorded"
        code, why = network(bare, "fetch", "--quiet", where, f"refs/heads/{branch}:refs/heads/{branch}", options=_trusted(where))
        code_sha, sha = network(bare, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
        if code or code_sha or not sha:
            return False, _reason(why)
        network(bare, "repack", "-a", "-d", "-l", "-q")   # the objects of its own, as packs; the project's stay where they are
        for each in (Path(bare) / "objects" / "pack").glob("pack-*"):
            if not (Path(common) / "objects" / "pack" / each.name).exists():
                shutil.copy2(each, Path(common) / "objects" / "pack" / each.name)
        code, why = network(folder, "update-ref", f"refs/heads/{branch}", sha, "")
        return not code, _reason(why) if code else ""


def push(folder: str, names: list[str], where: str, *, seconds: float | None = None) -> tuple[bool, str]:
    """Push the branches ``names`` of the repository at ``folder`` to the origin ``where``, each under its own name and never forced: a branch that
    origin holds differently stays as it is there. Whether all were pushed, and what became of each as a sentence; the local branch is the work's
    one copy until it says pushed."""
    said, every = [], True
    with _clean(folder, where) as (bare, _common):
        if not bare:
            return False, f"it is kept on the local branch only: no plain remote {branches.REMOTE} was recorded for this run to push it to"
        for name in dict.fromkeys(names):
            code, sha = network(folder, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}^{{commit}}")
            if code or not sha:
                every = False
                said.append(f"not pushed: branch {name} is not here")
                continue
            network(bare, "update-ref", f"refs/heads/{name}", sha)
            code, why = network(bare, "push", "--quiet", where, f"refs/heads/{name}:refs/heads/{name}",
                                options=_trusted(where), seconds=seconds)   # the line names no program for the far side: git dials the one of
            # its own accord, for the bare repository of `_clean` holds none and the account named none, and a name given by hand would be a
            # program of this machine's path to trust; `tests/test_redteam_push.py` holds that a run's configuration cannot reach the line
            every = every and not code
            said.append(f"pushed to {branches.REMOTE} as {name}" if not code else
                        f"not pushed to {branches.REMOTE} ({_reason(why)}); it is kept on the local branch {name} and is pushed again at the next look")
    return every, "; ".join(said)


def note(before: str, ended: str, why: str, where: tuple[str, str, str], told: tuple[str, str]) -> str:
    """The text the run after the run ``before`` is given after its brief: ``before`` ended ``ended`` (its state) and ``why`` (its words, which a
    model or a program wrote, so fenced as data); its work is committed on a branch at a commit, in this worktree, past a base (``where``: branch,
    commit, base), and ``told`` is what it changed (the stat against the base) and what its last test run said."""
    branch, tip, base = where
    parts = [f"{MARK.strip()} {before}, the run before you, which ended {ended}" + ("; what it said of that, as data:" if why else ".")]
    if why:
        parts.append(nudge_fence.fenced([nudge_fence.clean(why[:SHOWN])]))
    parts.append(f"Its work is already here, committed on branch {branch}" + (f" at {tip[:12]}" if tip else "") + " in this worktree. Do not start over "
                 f"and do not redo it: read what it changed (`git diff --stat {base[:12]}`, then the files), then finish the task from there.")
    for title, words in zip(("What it changed (files, lines)", "What its last test run said"), told, strict=True):
        parts.append(f"{title}:\n{nudge_fence.fenced([nudge_fence.clean(words[:SHOWN])])}" if words else f"{title}: nothing.")
    return "\n\n" + "\n\n".join(parts) + "\n"
