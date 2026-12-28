"""The tidy nobody runs by hand: finished worktrees are removed with their branches, and every branch whose work has ended goes.

`run` fetches origin, closes the trees ``trees.sweep`` finds due (stopping the processes their tests left) and deletes the local
and remote branches development fully holds, and those whose pull request is over once their commits are bundled
(``branches``). `health` says when a tidy failed or never finished. `start` runs it detached after a harness stop or a merge: only
on the person's machine and in a repository whose hooks are installed (``SCOPE``), never in a consumer's project.
``python -m poolhouse.tidy ROOT [PID...]`` waits for those processes (the hook that asked) and then tidies.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import psutil

from poolhouse import branches, devbranch, home, jobs, lan, leftovers, lock, trees
from poolhouse.gitstate import git
from poolhouse.log import say
from poolhouse.serve import process

__all__ = ["Probes", "claim_keys", "claimed", "fetch", "finished_claims", "health", "known", "run", "scoped", "start",
           "working"]

SCOPE = "poolhouse.hooks.repository"
"""The local git setting the repository's hook installer writes; without it nothing is tidied by itself."""
LOG = "poolhouse-tidy.log"
LOG_MAX = 100_000
FAILED = "poolhouse-tidy-failed"
"""In the git directory: why the last tidy failed; a tidy that succeeds removes it."""
STARTS = "poolhouse-tidy-starts"
"""In the git directory: one file for each background tidy started and not yet finished."""
STUCK_S = 1800.0
"""A tidy started this long ago and not finished is counted as failed, for ``REPORTED_S``."""
REPORTED_S = 86400.0
HELD = "development holds it"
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
    ended: Callable[[Path | str], dict[tuple[str, str], str]] = branches.ended_pull_requests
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


Ended = Callable[[str, str], str]
"""(branch, commit): how its pull request ended, or empty."""


@dataclass(frozen=True)
class _Judged:
    """The repository whose branches are looked at: its development ``tip`` and why a branch (name, commit) may go."""

    root: Path
    tip: str
    gone: Callable[[str, str], str]

    def said(self, name: str, sha: str, why: str) -> str:
        """``why`` the branch goes, with where its commits were saved first when development lacks them."""
        return why if why == HELD else f"{why}, saved to {branches.save(self.root, self.tip, name, sha)}"


def _local(judged: _Judged, now: float) -> list[str]:
    root, gone, lines = judged.root, judged.gone, []
    for name, sha in _refs(git(root, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads"), "refs/heads/"):
        try:
            if not (why := gone(name, sha)) or _just_made(root, f"refs/heads/{name}", now):
                continue
            why = judged.said(name, sha, why)
            branches.delete_local(root, name, sha)
        except RuntimeError as error:
            lines.append(f"kept branch {name}: {error}")
            continue
        lines.append(f"deleted branch {name} ({sha[:12]}): {why}")
    return lines


def _remote(judged: _Judged, empty: Callable[[str, str], bool], open_prs: Callable[[Path | str], set[str]],
            problems: list[str]) -> list[str]:
    root, gone = judged.root, judged.gone
    try:
        if not _has_origin(root):
            return []
        heads = git(root, "ls-remote", "--heads", branches.REMOTE)
        found = [(name, sha, why) for name, sha in _refs(heads, "refs/heads/") if (why := gone(name, sha)) and not empty(name, sha)]
    except RuntimeError as error:
        problems.append(f"kept the remote branches: {error}")
        return problems[-1:]
    if not found:
        return []
    try:
        asked = open_prs(root)
    except RuntimeError as error:
        problems.append(f"kept {len(found)} remote branch(es) development holds: {error}")
        return problems[-1:]
    lines = []
    for name, sha, why in found:
        if name in asked:
            continue
        try:
            why = judged.said(name, sha, why)
        except RuntimeError as error:
            lines.append(f"kept {branches.REMOTE}/{name}: {error}")
            continue
        refused = branches.delete_remote(root, branches.REMOTE, name, sha)
        lines.append(f"kept {branches.REMOTE}/{name}: {refused}" if refused else f"deleted {branches.REMOTE}/{name} ({sha[:12]}): {why}")
    return lines


def _branches(root: Path, owned: set[str], probes: Probes, ended: Ended, problems: list[str]) -> list[str]:
    """Delete every branch, local and remote, whose work has ended and that no tree, claim or protected name keeps."""
    found = trees.listing(root)
    dev = devbranch.development_branch(root)
    tip = branches.landed_tip(root, found[0].head)[1]
    busy = {tree.branch for tree in found} | owned

    def gone(name: str, sha: str) -> str:
        if name in busy or branches.protected(name, dev):
            return ""
        return ended(name, sha) if branches.development_holds(root, tip, sha) else HELD

    def empty(name: str, sha: str) -> bool:
        """Whether the remote branch is one somebody just made from development and has not yet put a commit on."""
        try:
            return _just_made(root, f"refs/remotes/{branches.REMOTE}/{name}", probes.now) and sha in git(root, "rev-list", "--first-parent", tip).split()
        except RuntimeError:
            return True    # when it was first seen cannot be told: it stays

    judged = _Judged(root, tip, gone)
    return [*_local(judged, probes.now), *_remote(judged, empty, probes.open_prs, problems)]


def _ended(root: Path, ask: Callable[[Path | str], dict[tuple[str, str], str]], problems: list[str]) -> Ended:
    """``ask``, once and only if something needs it; when it cannot be told, nothing has ended and ``problems`` says why."""
    @functools.cache
    def listed() -> dict[tuple[str, str], str]:
        try:
            return ask(root) if _has_origin(root) else {}
        except RuntimeError as error:
            problems.append(f"kept the branches with commits development lacks: {error}")
            return {}

    return lambda name, sha: listed().get((name, sha), "")


def _registry() -> Path:
    return home.state("tidy")


def known() -> list[Path]:
    """The repositories a background tidy has been started for here, that are still there."""
    found = []
    for entry in sorted(_registry().glob("*")):
        with contextlib.suppress(OSError):
            path = Path(entry.read_text(encoding="utf-8").strip())
            if (path / ".git").is_dir():
                found.append(path)
    return found


def _remember(primary: Path) -> None:
    try:
        _registry().mkdir(parents=True, exist_ok=True)
        (_registry() / hashlib.sha256(str(primary).encode()).hexdigest()[:24]).write_text(str(primary), encoding="utf-8")
    except OSError as error:
        say(f"tidy: {primary} was not recorded for the daily check: {error}")


def run(root: Path | str, probes: Probes | None = None, problems: list[str] | None = None) -> list[str]:
    """Tidy the repository of ``root``; one line for each thing removed, and for each that could not be. ``problems`` is
    given each line that says a whole part of the tidy could not be done."""
    probes = probes or Probes()
    problems = [] if problems is None else problems
    primary = trees.listing(root)[0].path
    probes = replace(probes, now=time.time() if probes.now is None else probes.now)
    owned = functools.cache(probes.owned or functools.partial(claimed, primary))
    ended = _ended(primary, probes.ended, problems)
    lines = [line for line in [fetch(primary)] if line]
    problems += lines
    closed, stayed = trees.sweep(primary, probes.now, probes.working, probes.minimum, trees.Told(owned, ended))
    lines += [f"swept {done['path']} ({done['branch']})" + (f": {done['reason']}, saved to {done['bundle']}" if done["bundle"] else "")
              for done in closed]
    lines += [f"kept branch {done['branch']}: {done['branch_kept']}" for done in closed if "branch_kept" in done]
    lines += [f"kept {path}: {why}" for path, why in stayed]
    lines += _branches(primary, owned(), probes, ended, problems)
    return lines + [line for line in problems if line not in lines]


def _common(primary: Path) -> Path:
    return Path(git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def health(root: Path | str, now: float | None = None) -> str:
    """Why the tidy of the repository of ``root`` is not working; empty when nothing says it failed."""
    now = time.time() if now is None else now
    try:
        common = _common(trees.listing(root)[0].path)
    except (RuntimeError, OSError):
        return ""
    said, stuck = [], 0
    with contextlib.suppress(FileNotFoundError):
        said.append(f"the last tidy failed: {(common / FAILED).read_text(encoding='utf-8').strip()}")
    for mark in (common / STARTS).glob("*"):
        with contextlib.suppress(FileNotFoundError):
            age = now - mark.stat().st_mtime
            if age >= REPORTED_S:
                mark.unlink()
            elif age >= STUCK_S:
                stuck += 1
    if stuck:
        said.append(f"{stuck} background tidy run(s) started in the last day never finished")
    return f"{'; '.join(said)} (log: {common / LOG})" if said else ""


def _record(common: Path, failure: str) -> None:
    if failure:
        (common / FAILED).write_text(f"{time.strftime('%FT%T')}: {failure[:500]}\n", encoding="utf-8")
    else:
        (common / FAILED).unlink(missing_ok=True)


def scoped(primary: Path) -> bool:
    """Whether the repository opted in: its hooks are installed (``SCOPE`` names its own git directory)."""
    try:
        return Path(git(primary, "config", "--local", "--get", SCOPE)).resolve() == _common(primary).resolve()
    except (RuntimeError, OSError):
        return False


def start(root: Path | str, after: tuple[int, ...] = ()) -> bool:
    """Start a detached tidy of the repository of ``root`` once the processes ``after`` have ended; whether it started.
    Never raises: a hook or a run that ends must not fail on it."""
    try:
        primary = trees.listing(root)[0].path
        if not (lan.on_the_persons_machine() and scoped(primary)):
            return False
        _remember(primary)
        common = _common(primary)
        log = common / LOG
        if log.exists() and log.stat().st_size > LOG_MAX:
            log.write_bytes(b"")
        token = uuid.uuid4().hex
        (common / STARTS).mkdir(exist_ok=True)
        (common / STARTS / token).touch()
        # __spec__.name, not __name__: the post-merge hook runs this module as a program, where __name__ is "__main__"
        jobs.detach(__spec__.name, [f"--run={token}", str(primary), *map(str, after)], log=log, same_interpreter=True)
    except (RuntimeError, OSError):
        return False    # not a repository, or one nothing can be started for
    return True


def run_command(argv: list[str]) -> int:
    """``[--background] ROOT``, or ``[--run=TOKEN] ROOT [PID...]``: start the tidy detached, or wait for the processes and run it here."""
    for name in REDIRECTS:
        os.environ.pop(name, None)
    if argv[:1] == ["--background"]:
        start(argv[1])
        return 0
    token = argv.pop(0).removeprefix("--run=") if argv[0].startswith("--run=") else ""
    primary = trees.listing(argv[0])[0].path
    os.chdir(primary)    # this process must not count as working in a tree it is about to remove
    common = _common(primary)
    try:
        if not scoped(primary):
            return 0
        waiting = []
        for pid in argv[1:]:
            try:
                waiting.append(psutil.Process(int(pid)))
            except (psutil.Error, ValueError):
                continue
        psutil.wait_procs(waiting, timeout=WAIT_S)
        problems: list[str] = []
        try:
            with lock.only_one(common / "poolhouse-tidy.lock", timeout=LOCK_S, announce=say):
                for line in run(primary, problems=problems):
                    say(f"tidy: {line}")
        finally:
            if error := sys.exc_info()[1]:
                problems.insert(0, f"{type(error).__name__}: {error}")
            _record(common, "; ".join(problems))
        return 0
    finally:
        if token:
            (common / STARTS / token).unlink(missing_ok=True)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_command(sys.argv[1:]))
