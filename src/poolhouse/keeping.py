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
    """The environment every git of here runs with: asked nothing, on no transport but the ones allowed. The account's home is put back when
    the process was started without one (`_account_home`), for git reads its global configuration there and finds its helpers: a detached
    runner with no ``HOME`` in its environment reaches an https origin with no helper at all, and what it prints is the card runner's repeated
    `fatal: could not read Username for 'https://github.com': terminal prompts disabled` while a push from the account's own shell, whose
    environment has its home, goes through with the helper the account configured there. What the account's ssh is stays where git looks for
    it (`transport_options`), never in a variable this process was started with, which another process may have written."""
    return {**os.environ, "HOME": _account_home(), "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": PROTOCOLS, "GIT_PROXY_COMMAND": ""}


def _account_home() -> str:
    """The home git reads its global configuration from, for whoever this runs as: the environment's ``HOME`` as git itself reads it, else
    ``USERPROFILE`` (what git for Windows reads), else `poolhouse.home`. A detached process of the host can be started with ``HOME`` empty or
    gone, which leaves git reading no global configuration — no helper for any address — and the push of a finished card's branch sign in to
    nobody. `poolhouse.home.user_home` is python's `Path.home`, which answers ``HOME`` too and so is no more than the same reading with the
    fallbacks python adds; it is asked last, for what the process was started with is exactly what git would have used had it been there."""
    return os.environ.get("HOME") or os.environ.get("USERPROFILE") or str(home.user_home())


def network(folder: str, *words: str, options: tuple[str, ...] = (), seconds: float | None = None) -> tuple[int, str]:
    """``git`` ``words`` in ``folder`` as this account runs git — with its home as the account's, whether or not the process was started with
    one (`_account_home`) — asked nothing, with no hook of the repository and no program a configuration names for these (``options`` are more
    `-c` settings), ended after ``seconds``; its exit status and what it printed."""
    argv = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *options, "-C", folder, *words]
    try:
        with tempfile.TemporaryFile() as printed:   # a file, not a pipe: a program git started that outlives it (a hung ssh) holds nothing open that is waited for
            done = subprocess.run(argv, stdout=printed, stderr=subprocess.STDOUT, timeout=PUSH_S if seconds is None else seconds, check=False,
                                  stdin=subprocess.DEVNULL, env=_env())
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
    """The `-c` settings that carry the credential helpers the account's own global configuration names, each key reset before its values are
    put back: the one key of the address ``where`` (`credential.<scheme>://<host>.helper`, the key git itself matches, how `gh auth` and the
    like set the account's working authentication for one host while leaving the bare key empty) and the bare `credential.helper` that answers
    for every host. No other host's key is read and none is put on the command line: what signs a push in is the account's own helpers for the
    host it dials, nothing else. A helper the account does not name is none, and the push is asked nothing (`GIT_TERMINAL_PROMPT=0`)."""
    keys = [f"credential.{host}.helper"] if (host := _host(where)) else []   # a local path has no host and needs no helper for one
    keys.append("credential.helper")   # the host's key first, as git reads it, then the bare one that answers for every host
    words: list[str] = []
    for key in keys:
        found = _account_config(key)   # the account's own places only: `--global --no-local` reads no repository's configuration
        words += ["-c", f"{key}="]   # each key is reset first: no helper from anywhere the account did not name survives the push
        words += [word for each in found for word in ("-c", f"{key}={each}")]   # an empty value is one too: how the account turns one off
    return tuple(words)


def _account_config(key: str) -> list[str]:
    """Every value the account's global git configuration gives ``key``; empty when it names none. Read with `--no-local`, so the
    configuration of whatever repository this runs in (the project's, which a run may have written) is never among them."""
    code, found = network(".", "config", "--global", "--no-local", "--get-all", key)
    return found.splitlines() if not code else []


def _ssh(where: str) -> str:
    """Whether a push to the address ``where`` dials ssh, and reads its transport there: a URL of that scheme, or a bare `git@host:path`."""
    scheme, _, _ = where.partition("://")
    return where.startswith("ssh://") or ("//" not in where and "@" in scheme and ":" in scheme)


def transport_options() -> tuple[str, ...]:
    """The `-c` settings that give a push the ssh of the account it runs as, as its environment names it (`GIT_SSH_COMMAND`): the runner's own,
    which a person sets on the machine that runs the card runner, so it belongs to the account as much as its credential helpers do. It is
    handed to `push`, `holds` and `fetch` by the one who asks them and is put after the account's `core.sshCommand`, so the ssh of the account
    answers for the transport either way and a push never dials a program the configuration of the repository being pushed names. An empty
    string is no answer: the account's ssh is what the account's environment does not name either."""
    carried = os.environ.get("GIT_SSH_COMMAND") or ""
    return () if not carried.strip() else ("-c", f"core.sshCommand={carried}")


def _transport(folder: str, where: str) -> tuple[str, ...]:
    """The `-c` settings that give a push the ssh it dials with and no way to be asked: the account's `core.sshCommand`, else plain `ssh`,
    never a program the configuration of the repository being pushed (or of a worktree of it) names, which a run could write. The account's
    places are read with `--no-local`, so no repository's configuration is among them, and `network` runs git with the account's home
    (`_account_home`), so a detached process started with none finds them too. A push is asked nothing (`GIT_TERMINAL_PROMPT=0`,
    `credential.interactive=never`, no `core.askPass`), and no proxy stands between it and the address. Where the account names no ssh of its
    own in its configuration, a caller that runs as the account hands its own over (`transport_options` in ``options``), which is what makes a
    push over ssh go through on the machine that names its transport there."""
    code, ssh = network(folder, "config", "--global", "--no-local", "--get", "core.sshCommand")
    settings = ["credential.interactive=never", "core.askPass=", "core.gitProxy="]
    if _ssh(where) and (not code and ssh.strip()):   # the account's ssh, only for a transport that reads it
        settings.append(f"core.sshCommand={ssh.strip()}")
    return tuple(word for setting in settings for word in ("-c", setting)) + _helpers(where)


def _trusted(folder: str, where: str) -> tuple[str, ...]:
    """The `-c` settings a push signs in with: the account's own helpers for the address ``where``, read from its global configuration only
    (never the project's), else none, and the account's own transport rather than any program a repository's configuration names."""
    return _transport(folder, where)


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
                                          options=_trusted(bare, where) + options, seconds=HOLDS_S if seconds is None else seconds)[0]


def fetch(folder: str, branch: str, where: str, *, options: tuple[str, ...] = ()) -> tuple[bool, str]:
    """Bring the branch ``branch`` from the origin ``where`` into the repository at ``folder`` as a branch of that name it does not hold yet (never
    over one it holds); whether it came, and why not. The objects come as packs copied from the bare repository, so no configuration of the
    project (an `insteadOf`, a helper) is part of the fetch (``options`` are more `-c` settings, for a caller that runs git on the account's
    places and none of its own)."""
    with _clean(folder, where) as (bare, common):
        if not bare:
            return False, f"this project has no plain remote {branches.REMOTE} recorded"
        code, why = network(bare, "fetch", "--quiet", where, f"refs/heads/{branch}:refs/heads/{branch}", options=_trusted(bare, where) + options)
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
                                options=_trusted(bare, where) + options, seconds=seconds)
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
