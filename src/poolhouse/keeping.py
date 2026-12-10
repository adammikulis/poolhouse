"""What keeps the work of a run that ended: the push of its branch to origin, and the words that tell the next run of the job what the run before
did. The branch and its worktree are the run's (`agent_task_tree`); nothing here knows a run, only a folder, branch names and what happened.

The push never runs what the repository's own configuration says: the project's `.git/config` is shared with every worktree, so a run that
writes it (it works with the account's whole reach) could name a program there as a remote's `receivepack`, a `credential.helper`, a
`core.sshCommand` or a `core.askPass`. The branch is pushed from a bare repository of its own that holds no configuration and reads the project's
objects as alternates; the address is the one recorded when the run started (`origin_of`, the remote's entries read as text before the run
could write them), only a plain address is used, the helpers that sign in are the account's own (its global configuration), never the
project's, and the ssh a push dials is the account's too — its `core.sshCommand`, or that of the account's environment (`transport_options`),
which the runner hands to every push of its branches.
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
    """The environment every git of here runs with: asked nothing, on no transport but the ones allowed, and with the account's home put back
    when the process was started without one (`_account_home`), for git reads its global configuration there and finds its helpers: a detached
    runner with no ``HOME`` reaches an https origin with no helper at all, and what it prints is the card runner's repeated `fatal: could not
    read Username for 'https://github.com': terminal prompts disabled` while a push from the account's own shell, whose environment has its
    home, goes through with the helper the account configured there."""
    return {**os.environ, "HOME": _account_home(), "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": PROTOCOLS, "GIT_PROXY_COMMAND": ""}


def _account_home() -> str:
    """The home git reads its global configuration from: the environment's ``HOME`` as git itself reads it, else ``USERPROFILE`` (what git for
    Windows reads), else the account's home as `poolhouse.home` names it. A detached process of the host can be
    started with ``HOME`` empty or gone, which leaves git reading no global configuration — no helper for any address — and the push of a
    finished card's branch sign in to nobody: `fatal: could not read Username for 'https://github.com': terminal prompts disabled`, while
    `git push` from the account's own shell, whose environment has its home, goes through with the helper the account set there."""
    return os.environ.get("HOME") or os.environ.get("USERPROFILE") or str(home.user_home())


def network(folder: str, *words: str, options: tuple[str, ...] = (), seconds: float | None = None) -> tuple[int, str]:
    """``git`` ``words`` in ``folder`` as this account runs git — with its home as the account's, whether or not the process was started with
    one (`_account_home`) — asked nothing, with no hook of the repository and no program a configuration names for these (``options`` are more
    `-c` settings), ended after ``seconds``; its exit status and what it printed."""
    argv = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *options, "-C", folder, *words]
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
    back. The bare `credential.helper` comes first — the place a person's authentication for every host stands, which a local path and a host
    the account names none under are signed in with alone — and then the one key of the address's host (`credential.<scheme>://<host>.helper`,
    the key git itself matches, how `gh auth` and the like set the account's working authentication for one host while leaving the bare key
    empty). A `-c` value for a key git reads after the configuration's, and the last of them is the one it uses: standing the host's key last
    makes the account's helper for this one host answer for the address it dials, and resetting it there turns off a host's helper the account
    keeps in no key but the bare one. No other host's key is read and none is put on the command line: what signs a push in is what the account
    stands there, nothing else. A helper the account does not name is none, and the push is asked nothing (`GIT_TERMINAL_PROMPT=0`)."""
    keys = ["credential.helper"]   # the bare one first, for every address, local ones included
    if host := _host(where):   # then the host's own key, whose value git reads last and uses: the account's helper for this one host
        keys.append(f"credential.{host}.helper")   # a local path has no host and needs no helper for one
    words: list[str] = []
    for key in keys:   # the bare key first, then the host's own: git reads the last value it matches, so the host's helper answers for it
        words += ["-c", f"{key}="]   # each key is reset: no helper from anywhere the account did not name survives the push
        words += [word for each in _account_config(key) for word in ("-c", f"{key}={each}")]   # an empty value is one too: how the account turns one off
    return tuple(words)


def _account_config(key: str) -> list[str]:
    """Every value the account's global configuration gives ``key``; empty when it names none. Asked of git with `--global` alone, which
    answers from the account's own configuration and from nothing else, and run from outside every repository so no repository is even the one
    git looks at. A run writes the configuration of the project it works in, and that of a worktree of it (`extensions.worktreeConfig`), which
    git reads from inside without `--global`; what signs a push in and the ssh it dials are therefore never read from the repository being
    pushed at all, and each key is reset before the account's values are put back (`_helpers`)."""
    code, found = network(str(home.user_home()), "config", "--global", "--get-all", key)
    return [each.strip() for each in found.splitlines() if each.strip()] if not code else []


def transport_options(where: str = "") -> tuple[str, ...]:
    """The `-c` settings that give a push over ssh the ssh of the account it runs as, as that account's environment names it
    (`GIT_SSH_COMMAND`): what a person sets on the machine that runs the card runner, so it belongs to the account as much as its credential
    helpers do. The one who asks for a push, a fetch or a look at origin hands it over, standing as the caller of `keeping.push` and its
    friends, and `push` puts what it gives after its own settings, so the ssh of the account answers for the transport either way and a push
    never dials a program the configuration of the repository being pushed names. Only for an address that dials ssh (``where``), for a
    program the environment names is run by no other transport; an empty one is no answer."""
    carried = os.environ.get("GIT_SSH_COMMAND") or ""
    return () if not (carried.strip() and _host(where).startswith("ssh://")) else ("-c", f"core.sshCommand={carried}")


def _transport(where: str) -> tuple[str, ...]:
    """The `-c` settings that give a push over ssh the ssh the account dials with, and no way to be asked: where the address dials ssh, the ssh
    the account's own global configuration names, and no ssh before it (`transport_options` stands after these in ``options``, so the account's
    environment answers for the transport where its configuration names none, and a plain `ssh` is what git dials when the account named none
    anywhere). None of it is read from the configuration of the repository being pushed or of a worktree of it, which a run could write. A push
    is asked nothing (`GIT_TERMINAL_PROMPT=0`, `credential.interactive=never`, no `core.askPass`), and no proxy stands between it and the
    address."""
    ssh = _account_config("core.sshCommand")   # the account's places alone: no repository's configuration is read here
    settings = ["credential.interactive=never", "core.askPass=", "core.gitProxy="]
    if _host(where).startswith("ssh://") and ssh:   # the account names no ssh: git dials its plain one of its own accord
        settings.append(f"core.sshCommand={ssh[-1]}")   # the account's ssh, and the environment's after it (`transport_options`)
    return tuple(word for setting in settings for word in ("-c", setting))


def _trusted(where: str) -> tuple[str, ...]:
    """The `-c` settings a push signs in with: the account's own transport, and its own helpers for the address ``where``, each key reset
    before its values are put back — the account's, read from where the account's own authentication stands, never the project's, which a run
    could have written."""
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


def holds(folder: str, branch: str, where: str, *, seconds: float | None = None, options: tuple[str, ...] = ()) -> bool:
    """Whether the origin ``where`` holds the branch ``branch``, asked from a bare repository with no configuration for at most ``seconds``
    (``options`` are more `-c` settings, for a caller that runs git on the account's places and none of its own)."""
    with _clean(folder, where) as (bare, _common):
        return bool(bare) and not network(bare, "ls-remote", "--exit-code", where, f"refs/heads/{branch}",
                                          options=_trusted(where) + options, seconds=HOLDS_S if seconds is None else seconds)[0]


def fetch(folder: str, branch: str, where: str, *, options: tuple[str, ...] = ()) -> tuple[bool, str]:
    """Bring the branch ``branch`` from the origin ``where`` into the repository at ``folder`` as a branch of that name it does not hold yet (never
    over one it holds); whether it came, and why not. The objects come as packs copied from the bare repository, so no configuration of the
    project (an `insteadOf`, a helper) is part of the fetch (``options`` are more `-c` settings, for a caller that runs git on the account's
    places and none of its own)."""
    with _clean(folder, where) as (bare, common):
        if not bare:
            return False, f"this project has no plain remote {branches.REMOTE} recorded"
        code, why = network(bare, "fetch", "--quiet", where, f"refs/heads/{branch}:refs/heads/{branch}", options=_trusted(where) + options)
        code_sha, sha = network(bare, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
        if code or code_sha or not sha:
            return False, _reason(why)
        network(bare, "repack", "-a", "-d", "-l", "-q")   # the objects of its own, as packs; the project's stay where they are
        for each in (Path(bare) / "objects" / "pack").glob("pack-*"):
            if not (Path(common) / "objects" / "pack" / each.name).exists():
                shutil.copy2(each, Path(common) / "objects" / "pack" / each.name)
        code, why = network(folder, "update-ref", f"refs/heads/{branch}", sha, "")
        return not code, _reason(why) if code else ""


def push(folder: str, names: list[str], where: str, *, seconds: float | None = None, options: tuple[str, ...] = ()) -> tuple[bool, str]:
    """Push the branches ``names`` of the repository at ``folder`` to the origin ``where``, each under its own name and never forced: a branch that
    origin holds differently stays as it is there. Whether all were pushed, and what became of each as a sentence; the local branch is the work's
    one copy until it says pushed (``options`` are more `-c` settings, for a caller that runs git on the account's places and none of its own)."""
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
            code, why = network(bare, "push", "--quiet", "--receive-pack=git-receive-pack", where, f"refs/heads/{name}:refs/heads/{name}",
                                options=_trusted(where) + options, seconds=seconds)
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
