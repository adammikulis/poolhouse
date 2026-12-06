"""The tidy nobody runs by hand: finished worktrees are removed with their branches, and every branch development holds goes.

`run` fetches origin, closes the trees ``trees.sweep`` finds due (stopping the processes their tests left) and deletes the local
and remote branches development fully holds (``branches``). `start` runs it detached after a harness stop or a merge: only
on the person's machine and in a repository whose hooks are installed (``SCOPE``), never in a consumer's project.
``python -m poolhouse.tidy ROOT [PID...]`` waits for those processes (the hook that asked) and then tidies.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil

from poolhouse import branches, devbranch, jobs, lan, leftovers, lock, trees
from poolhouse.gitstate import git
from poolhouse.log import say
from poolhouse.serve import process

__all__ = ["Probes", "claim_keys", "claimed", "fetch", "finished_claims", "run", "start", "working"]

SCOPE = "poolhouse.hooks.repository"
"""The local git setting the repository's hook installer writes; without it nothing is tidied by itself."""
LOG = "poolhouse-tidy.log"
LOG_MAX = 100_000
ASK_S = 30.0
NETWORK_S = 60.0
WAIT_S = 30.0
LOCK_S = 600.0
REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE", "GIT_PREFIX")
"""The variables a git hook sets that would point every git command at the repository that ran it."""


def working() -> list[str | None]:
    """The working directory of every process but this one and those above it."""
    return process.working_directories(skip=leftovers.own())


def claim_keys(listing: str, done: set[tuple[str, str]] = frozenset()) -> set[str]:
    """The keys of the worktree and branch claims in the JSON ``listing``, but for each (owner, key) of ``done``;
    ValueError when it is not JSON."""
    return {row["key"] for row in json.loads(listing) if isinstance(row, dict) and row.get("kind") in ("branch", "worktree")
            and isinstance(row.get("key"), str) and (row.get("owner"), row["key"]) not in done}


def finished_claims(root: Path | str) -> set[tuple[str, str]]:
    """(owner, key) of the claims that hold nothing any more: an agent's own on the tree it finished and on its branch."""
    on = {str(tree.path): tree.branch for tree in trees.listing(root)}
    return {(agent, key) for path, (_when, agent) in trees.finished(root).items() if agent for key in (path, on.get(path, ""))}


def claimed(root: Path) -> set[str]:
    """The live claims as the board lists them; empty, with a line saying so, when it does not answer."""
    try:
        done = subprocess.run(["poolhouse-workspace", "claims", "--json"], cwd=root, capture_output=True, text=True,
                              check=False, timeout=ASK_S, stdin=subprocess.DEVNULL)
        if done.returncode:
            raise ValueError(done.stderr.strip()[:200])
        return claim_keys(done.stdout, finished_claims(root))
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        say(f"tidy: the claims could not be read, so none holds a tree: {error}")
        return set()


@dataclass(frozen=True)
class Probes:
    """What a tidy asks of the machine; a test replaces them."""

    owned: Callable[[], set[str]] | None = None
    """The paths and branches a live agent holds; `claimed` when none is given."""
    working: Callable[[], list[str | None]] = working
    open_prs: Callable[[Path | str], set[str]] = branches.open_pull_requests
    minimum: float = trees.MIN_AGE_S
    now: float | None = None


def _has_origin(root: Path) -> bool:
    return branches.REMOTE in git(root, "remote").split()


def fetch(root: Path) -> str:
    """Fetch origin, dropping the branches it no longer has; empty, or the line saying why it could not."""
    try:
        if not _has_origin(root):
            return ""
        done = subprocess.run(["git", "-C", str(root), "fetch", "--prune", "--quiet", branches.REMOTE], capture_output=True,
                              text=True, check=False, timeout=NETWORK_S, stdin=subprocess.DEVNULL,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        return f"kept what was merged since the last fetch: origin could not be fetched ({error})"
    return "" if not done.returncode else f"kept what was merged since the last fetch: {done.stderr.strip()[-200:]}"


def _just_made(root: Path, ref: str, now: float) -> bool:
    """Whether the branch ``ref`` was made (a remote one: first seen here) less than a day ago and has no history beyond its creation."""
    stamps = git(root, "reflog", "show", "--format=%ct", ref).split()
    return len(stamps) == 1 and now - float(stamps[0]) < trees.NEW_MIN_AGE_S


def _refs(listing: str, prefix: str) -> list[tuple[str, str]]:
    """(name, commit) of each ``commit<space or tab>prefix+name`` line."""
    rows = (line.split() for line in listing.splitlines())
    return [(ref.removeprefix(prefix), sha) for sha, ref in rows if ref.startswith(prefix)]


def _local(root: Path, held: Callable[[str, str], bool], now: float) -> list[str]:
    lines = []
    for name, sha in _refs(git(root, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads"), "refs/heads/"):
        try:
            if not held(name, sha) or _just_made(root, f"refs/heads/{name}", now):
                continue
            branches.delete_local(root, name, sha)
        except RuntimeError as error:
            lines.append(f"kept branch {name}: {error}")
            continue
        lines.append(f"deleted branch {name} ({sha[:12]}): development holds it")
    return lines


def _remote(root: Path, held: Callable[[str, str], bool], empty: Callable[[str, str], bool],
            open_prs: Callable[[Path | str], set[str]]) -> list[str]:
    try:
        if not _has_origin(root):
            return []
        heads = git(root, "ls-remote", "--heads", branches.REMOTE)
        found = [(name, sha) for name, sha in _refs(heads, "refs/heads/") if held(name, sha) and not empty(name, sha)]
    except RuntimeError as error:
        return [f"kept the remote branches: {error}"]
    if not found:
        return []
    try:
        asked = open_prs(root)
    except RuntimeError as error:
        return [f"kept {len(found)} remote branch(es) development holds: {error}"]
    lines = []
    for name, sha in found:
        if name in asked:
            continue
        why = branches.delete_remote(root, branches.REMOTE, name, sha)
        lines.append(f"kept {branches.REMOTE}/{name}: {why}" if why
                     else f"deleted {branches.REMOTE}/{name} ({sha[:12]}): development holds it")
    return lines


def _branches(root: Path, owned: set[str], probes: Probes, now: float) -> list[str]:
    """Delete every branch, local and remote, that development holds and that no tree, claim or protected name keeps."""
    found = trees.listing(root)
    dev = devbranch.development_branch(root)
    tip = branches.landed_tip(root, found[0].head)[1]
    busy = {tree.branch for tree in found} | owned

    def held(name: str, sha: str) -> bool:
        return name not in busy and not branches.protected(name, dev) and not branches.development_holds(root, tip, sha)

    def empty(name: str, sha: str) -> bool:
        """Whether the remote branch is one somebody just made from development and has not yet put a commit on."""
        try:
            return _just_made(root, f"refs/remotes/{branches.REMOTE}/{name}", now) and sha in git(root, "rev-list", "--first-parent", tip).split()
        except RuntimeError:
            return True    # when it was first seen cannot be told: it stays

    return [*_local(root, held, now), *_remote(root, held, empty, probes.open_prs)]


def run(root: Path | str, probes: Probes | None = None) -> list[str]:
    """Tidy the repository of ``root``; one line for each thing removed, and for each that could not be."""
    probes = probes or Probes()
    primary = trees.listing(root)[0].path
    now = time.time() if probes.now is None else probes.now
    owned = functools.cache(probes.owned or functools.partial(claimed, primary))
    lines = [line for line in [fetch(primary)] if line]
    closed, stayed = trees.sweep(primary, now, probes.working, probes.minimum, owned)
    lines += [f"swept {done['path']} ({done['branch']})" for done in closed]
    lines += [f"kept branch {done['branch']}: {done['branch_kept']}" for done in closed if "branch_kept" in done]
    lines += [f"kept {path}: {why}" for path, why in stayed]
    return lines + _branches(primary, owned(), probes, now)


def _scoped(primary: Path) -> bool:
    """Whether the repository opted in: its hooks are installed (``SCOPE`` names its own git directory)."""
    try:
        common = git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir")
        return Path(git(primary, "config", "--local", "--get", SCOPE)).resolve() == Path(common).resolve()
    except (RuntimeError, OSError):
        return False


def start(root: Path | str, after: tuple[int, ...] = ()) -> bool:
    """Start a detached tidy of the repository of ``root`` once the processes ``after`` have ended; whether it started.
    Never raises: a hook or a run that ends must not fail on it."""
    try:
        primary = trees.listing(root)[0].path
        if not (lan.on_the_persons_machine() and _scoped(primary)):
            return False
        log = Path(git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir")) / LOG
        if log.exists() and log.stat().st_size > LOG_MAX:
            log.write_bytes(b"")
        jobs.detach(__name__, [str(primary), *map(str, after)], log=log, same_interpreter=True)
    except (RuntimeError, OSError):
        return False    # not a repository, or one nothing can be started for
    return True


def run_command(argv: list[str]) -> int:
    """``[--background] ROOT [PID...]``: start the tidy detached, or wait for the processes and run it here."""
    for name in REDIRECTS:
        os.environ.pop(name, None)
    if argv[:1] == ["--background"]:
        start(argv[1])
        return 0
    primary = trees.listing(argv[0])[0].path
    os.chdir(primary)    # this process must not count as working in a tree it is about to remove
    if not _scoped(primary):
        return 0
    waiting = []
    for pid in argv[1:]:
        try:
            waiting.append(psutil.Process(int(pid)))
        except (psutil.Error, ValueError):
            continue
    psutil.wait_procs(waiting, timeout=WAIT_S)
    common = Path(git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    with lock.only_one(common / "poolhouse-tidy.lock", timeout=LOCK_S, announce=say):
        for line in run(primary):
            say(f"tidy: {line}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_command(sys.argv[1:]))
