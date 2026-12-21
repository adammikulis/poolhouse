"""Keep this device on the newest build its pool runs, and on the newest development code at origin, without asking.

An update happens at most once a day and only while no compute runs here (`deferred`). It happens at once when this device
cannot otherwise sync with a member (that member speaks a newer wire version) or when a person asks (`update_once(now=True)`,
"Update now" in the app). A change to documentation or tests alone builds nothing. A source checkout
fast-forwards its development branch and runs `runtime ensure` (build, health check, node swap, rollback); a release
install takes the signed update path. A checkout left on a branch origin has deleted returns to the development branch
when it holds nothing that branch lacks. A held or queued lease survives the restart, so only a test shard run here or a
running build makes the update wait. A failure rolls back and is tried again after 15 seconds, doubling to 5 minutes.
Every outcome is audited. `poolhouse runtime pin` turns it off.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from poolhouse import caller, devbranch, node_pool, runtime, runtime_inputs, runtime_store
from poolhouse.activity import writer
from poolhouse.fleet import updates
from poolhouse.lock import held_by

KIND = "runtime.update"
PIN_ENV = "POOLHOUSE_BUILD_PINNED"
OFF_ENV = "POOLHOUSE_BUILD_UPDATE"
# Seconds before the same failure is tried again: BACKOFF_S, doubling with each repeat up to BACKOFF_MAX_S.
BACKOFF_S = 15.0
BACKOFF_MAX_S = 300.0
EVERY_S = 120.0
DAY_S = 86400.0
CAUSE_CHARS = 100
VARYING = re.compile(r"[0-9a-f]{7,}|/\S+|\d+")


@dataclass(frozen=True, slots=True)
class Result:
    """What one look at the pool's build did: current, pinned, off, no-node, waiting, updated or failed."""

    action: str
    detail: str = ""
    target: int = 0


def pinned() -> bool:
    """Whether a person pinned this device's build (the environment or ``poolhouse runtime pin``)."""
    return os.environ.get(PIN_ENV, "").lower() in {"1", "yes", "on"} or runtime_store.read_state().get("pinned") is True


def pin(on: bool) -> None:
    """Pin this device's build, or let it follow the pool again."""
    runtime_store.write_state({"pinned": True if on else None})


def count(commit: str, checkout: Path | None) -> int:
    """How many commits sit behind ``commit``: the order builds are compared in. 0 when it cannot be told."""
    if not runtime.COMMIT.fullmatch(commit) or checkout is None:
        return 0
    known = runtime_store.read_state().get("seqs")
    known = known if isinstance(known, dict) else {}
    if isinstance(known.get(commit), int):
        return known[commit]
    done = subprocess.run(["git", "-C", str(checkout), "rev-list", "--count", "--end-of-options", commit], capture_output=True, text=True, timeout=60, check=False)
    if done.returncode or not done.stdout.strip().isdigit():
        return 0
    runtime_store.write_state({"seqs": {**known, commit: int(done.stdout)}})
    return int(done.stdout)


def checkout_of() -> Path | None:
    """The source checkout the installed runtime was built from, or None for a release install."""
    named = runtime_store.read_state().get("checkout")
    return Path(str(named)) if named and (Path(str(named)) / ".git").exists() else None


def selected_build() -> tuple[str, int]:
    """The selected runtime's commit and order, which a node started now advertises; ("", 0) when the selection names no commit."""
    commit = str(runtime_store.selection().get("commit", ""))
    return (commit, count(commit, checkout_of())) if runtime.COMMIT.fullmatch(commit) else ("", 0)


def node_args() -> list[str]:
    """The flags that tell a starting node which build it is: the selected runtime's commit and order, and whether it is pinned."""
    commit, seq = selected_build()
    args = ["--build-id", commit, "--build-seq", str(seq)] if commit else []
    return [*args, *(["--pinned"] if pinned() else [])]


def advertises_other(said: dict) -> bool:
    """Whether the node that answered ``said`` advertises another build than the selected runtime's. A node keeps the build it was
    started with, so such a node has to be started again, also when its binary is the selected one. An order that cannot be told
    (0) is not compared."""
    if "build" not in said:  # nothing answered, so nothing is looked up
        return False
    commit, seq = selected_build()
    return bool(commit) and (said["build"] != commit or (seq > 0 and said.get("build_seq") != seq))


def newest(pool: dict) -> dict | None:
    """The active member running the newest build, when it is newer than this device's; else None."""
    mine = int((pool.get("build") or {}).get("build_seq") or 0)
    rows = [m for m in pool.get("members", []) if m.get("status") == "active" and not m.get("self") and int(m.get("build_seq") or 0) > mine]
    return max(rows, key=lambda m: int(m["build_seq"])) if rows else None


def incompatible(pool: dict) -> bool:
    """Whether a member speaks a newer wire version than this device, so the two cannot sync until this device is updated."""
    mine = int((pool.get("build") or {}).get("wire") or 0)
    return bool(mine) and any(int(m.get("wire") or 0) > mine for m in pool.get("members", []) if m.get("status") == "active" and not m.get("self"))


def updated_at() -> float:
    """When this device last moved to a new build, else 0."""
    state = runtime_store.read_state()
    built, last = state.get("last_success"), state.get("update")
    return max(float(built.get("at") or 0) if isinstance(built, dict) else 0.0,
               float(last.get("at") or 0) if isinstance(last, dict) and last.get("last") == "updated" else 0.0)


def deferred(pool: dict | None, now: float) -> str:
    """Why an update nobody asked for does not run yet, or '': once a day and only while no compute runs here, unless a member
    can only be reached by updating."""
    if pool is not None and incompatible(pool):
        return ""
    if (last := updated_at()) and (age := now - last) < DAY_S:
        return f"this device was updated {max(age, 0) / 3600:.0f} h ago and updates once a day (Update now in the app does it at once)"
    if pool is not None and (working := (pool.get("leases") or {}).get("working")):
        return f"{working} compute lease(s) run here; the daily update waits until this device is idle"
    return ""


def in_the_way(pool: dict) -> str:
    """Why this device cannot be updated now, or ''. A held or queued lease does not count: it is on the node's disk and survives
    the node's restart. A test shard run here for another device ends with the node, and a stale device takes no new one."""
    if shards := (pool.get("leases") or {}).get("shards"):
        return f"{shards} test shard(s) run here for another device"
    lock = runtime.directory() / "deploy.lock"
    return f"a runtime build is running ({holder})" if lock.exists() and (holder := held_by(lock)) else ""


def _fetch(checkout: Path, run: Callable[[list[str]], tuple[int, str]], url: str, branch: str) -> tuple[int, str]:
    """Fetch ``branch`` from origin into its remote-tracking ref."""
    refspec = f"{branch}:refs/remotes/origin/{branch}"
    if Path(url).is_dir():  # an origin on this machine (a bare repository): no network, so no network guard
        done = subprocess.run(["git", "-C", str(checkout), "fetch", "--", url, refspec], capture_output=True, text=True, timeout=updates.GIT_TIMEOUT, check=False)
        return done.returncode, f"{done.stdout}{done.stderr}".strip()
    try:
        updates.check_remote(url, branch)
    except updates.UpdateError as exc:
        return 1, str(exc)
    return run(["fetch", "--", url, refspec])


def fast_forward(checkout: Path) -> tuple[int, str]:
    """Fetch the development branch from the checkout's own origin and fast-forward it; never anything else."""
    run = updates.git_in(checkout)
    branch = devbranch.development_branch(checkout)
    rc, current = run(["branch", "--show-current"])
    if rc or current != branch:
        return 1, f"{checkout} is on {current or 'a detached HEAD'}, not the development branch {branch}"
    rc, url = run(["config", "--get", "remote.origin.url"])
    if rc or not url:
        return 1, f"{checkout} has no origin to follow"
    if not updates.BRANCH.fullmatch(branch) or ".." in branch or branch.endswith((".lock", "/")):
        return 1, f"{branch!r} is not a branch name"
    rc, text = _fetch(checkout, run, url, branch)
    if rc and "couldn't find remote ref" in text and branch != devbranch.configured() and _was_published(run, branch):
        return _return_to_development(checkout, run, url, branch)
    if rc:
        return rc, f"could not fetch {branch}: {text}"
    return run(["merge", "--ff-only", "--no-overwrite-ignore", f"refs/remotes/origin/{branch}"])


def _was_published(run: Callable[[list[str]], tuple[int, str]], branch: str) -> bool:
    """Whether ``branch`` was pushed to origin under its own name: a new branch that was never pushed is a person's work."""
    rc, merged = run(["config", "--get", f"branch.{branch}.merge"])
    return not rc and merged == f"refs/heads/{branch}"


def _return_to_development(checkout: Path, run: Callable[[list[str]], tuple[int, str]], url: str, gone: str) -> tuple[int, str]:
    """Put a checkout whose branch no longer exists at origin (merged and deleted) back on the development branch, so the
    runtime built from it follows the code again. Only a clean checkout whose work all sits in the development branch moves."""
    branch = devbranch.configured()
    rc, text = _fetch(checkout, run, url, branch)
    if rc:
        return rc, f"could not fetch {branch}: {text}"
    rc, dirty = run(["status", "--porcelain", "--untracked-files=no"])
    if rc or dirty:
        return 1, f"{checkout} is on {gone}, which origin no longer has, and holds changes; it cannot follow {branch} until they are committed or removed"
    for ref in ("HEAD", f"refs/heads/{branch}"):
        if run(["rev-parse", "--verify", "--quiet", ref])[0]:
            continue  # no local branch of that name yet
        if run(["merge-base", "--is-ancestor", ref, f"refs/remotes/origin/{branch}"])[0]:
            return 1, f"{checkout} is on {gone}, which origin no longer has, and {ref} holds commits {branch} lacks"
    return run(["checkout", "--no-overwrite-ignore", "-B", branch, "--track", f"origin/{branch}"])


def rebuild(checkout: Path) -> tuple[int, str]:
    """Build, check, select and swap in the checkout's HEAD: `runtime ensure`, which rolls back on its own failures."""
    argv = [sys.executable, "-m", "poolhouse.runtime_cli", "ensure", "--decided", "--no-update", "--checkout", str(checkout)]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=updates.PIP_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)[-2000:]
    return done.returncode, f"{done.stdout}{done.stderr}".strip()[-2000:]


def reselect(commit: str) -> tuple[int, str]:
    """Select the runtime of ``commit`` again after a failed update."""
    done = subprocess.run([sys.executable, "-m", "poolhouse.runtime_cli", "rollback", "--to", commit], capture_output=True, text=True, timeout=600, check=False)
    return done.returncode, f"{done.stdout}{done.stderr}".strip()[-500:]


@dataclass(frozen=True, slots=True)
class Steps:
    """The seams a test replaces: git, the build, the rollback, the release path and the clock."""

    fetch: Callable[[Path], tuple[int, str]] = fast_forward
    ensure: Callable[[Path], tuple[int, str]] = rebuild
    rollback: Callable[[str], tuple[int, str]] = reselect
    release: Callable[[], dict] = updates.apply_if_newer
    selected: Callable[[], str] = updates.selected_commit
    head: Callable[[Path], str] = lambda checkout: updates.git_in(checkout)(["rev-parse", "HEAD"])[1]
    published: Callable[[Path], str] = lambda checkout: updates.git_in(checkout)(["rev-parse", "@{upstream}"])[1]
    contains: Callable[[Path, str, str], bool] = lambda checkout, older, newer: updates.git_in(checkout)(["merge-base", "--is-ancestor", older, newer])[0] == 0
    now: Callable[[], float] = time.time
    unchanged: Callable[[Path, str, str], bool] = runtime_inputs.documentation_only


def _record(result: Result, cause: str, fails: int, next_at: float, now: float) -> Result:
    runtime_store.write_state({"update": {"last": result.action, "detail": result.detail[:300], "target": result.target, "at": now,
                                          "cause": cause, "fails": fails, "next_at": next_at}})
    return result


def _audit(result: Result, agent: str = "") -> Result:
    writer.record(KIND, actor=f"agent:{agent}" if agent else None, subject=str(runtime_store.selection().get("commit", "")), outcome=result.action,
                  meta={"command": "update", "agent": agent, "person": not caller.marked(), "detail": result.detail[:150]})
    return result


def update_once(state: Path | None = None, *, steps: Steps | None = None, agent: str = "", pool: dict | None = None,
                now: bool = False) -> Result:
    """Look at the pool's builds and bring this device current when it is behind, an update is due and nothing is in the way.
    ``now`` is a person asking: it neither waits for the daily time, an idle device nor a failed attempt's backoff."""
    steps = steps or Steps()
    if os.environ.get(OFF_ENV) == "off":
        return Result("off", f"{OFF_ENV}=off")
    if pinned():
        return Result("pinned", "this device's build is pinned: it is left as it is")
    why = ""
    if pool is None:
        pool, why = node_pool.ask(state)
    if pool is None:
        return Result("no-node", f"no node answers ({why}), so no member's build is known")
    ahead, at = newest(pool), steps.now()
    held = runtime_store.read_state().get("update")
    held = held if isinstance(held, dict) else {}
    target = int(ahead["build_seq"]) if ahead is not None else 0
    if not now and at < float(held.get("next_at") or 0):
        return Result("waiting", f"waiting to try again after {held.get('detail', 'a failed update')}", target)
    if why := in_the_way(pool):
        return Result("waiting", f"{why}; the update waits", target)
    if not now and (why := deferred(pool, at)):
        return Result("waiting", why, target)
    if ahead is None:
        target, failure = _origin_target(steps, held, at)
        if failure is not None:
            return _audit(failure, agent)
        if not target:
            runtime_store.write_state({"update": None})
            return Result("current")
    result = _catch_up(steps, target, held, at)
    return result if result.action == "current" else _audit(result, agent)


def _origin_target(steps: Steps, held: dict, now: float) -> tuple[int, Result | None]:
    """The order of the development branch's tip when origin holds a build newer than the selected runtime (so a device
    follows the code with no member ahead of it), else 0; a failed look is a failed update. A checkout with commits of its
    own is left alone, and so is a selected runtime that is not on the tip's history (a reviewed one, deployed on purpose)."""
    checkout = checkout_of()
    if checkout is None:
        return 0, None
    code, text = steps.fetch(checkout)
    if code:
        return 0, _failed("fetch", text, held, now, 0)
    if devbranch.development_branch(checkout) != devbranch.configured():   # a feature branch is built only for a member ahead
        return 0, None
    tip, selected = steps.head(checkout), steps.selected()
    if not runtime.COMMIT.fullmatch(tip) or tip == selected or tip != steps.published(checkout):
        return 0, None
    if selected and (not steps.contains(checkout, selected, tip) or steps.unchanged(checkout, selected, tip)):
        return 0, None
    return count(tip, checkout), None


def _failed(stage: str, text: str, held: dict, now: float, target: int) -> Result:
    """Record a failed update: its cause, and the wait before the same cause is tried again."""
    text = text or "the build did not become the selected runtime"
    cause = _cause(stage, text)
    fails = int(held.get("fails") or 0) + 1 if held.get("cause") == cause else 1
    wait = min(BACKOFF_S * 2 ** (fails - 1), BACKOFF_MAX_S)
    return _record(Result("failed", text[-300:], target), cause, fails, now + wait, now)


def _cause(stage: str, text: str) -> str:
    """The step that failed and its first line without the numbers and paths that differ between attempts."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    return f"{stage}: {VARYING.sub('#', first)[:CAUSE_CHARS]}"


def _catch_up(steps: Steps, target: int, held: dict, now: float) -> Result:
    previous, checkout = steps.selected(), checkout_of()
    stage = "release"
    if checkout is None:
        done = steps.release()
        code, text = (0, str(done.get("version", ""))) if done.get("ok") else (1, str(done.get("error", "release update failed")))
    else:
        stage = "fetch"
        code, text = steps.fetch(checkout)
        if code == 0 and previous and steps.unchanged(checkout, previous, steps.head(checkout)):
            return Result("current", "only documentation and tests changed since this build", target)
        if code == 0:
            stage = "ensure"
            code, text = steps.ensure(checkout)
    if code == 0 and (checkout is None or steps.selected() != previous or count(steps.selected(), checkout) >= target):
        return _record(Result("updated", text[-200:], target), "", 0, 0.0, now)
    if previous and steps.selected() != previous:
        steps.rollback(previous)
        text = f"{text}; rolled back to {previous[:7]}"
    elif code == 0:
        stage = "select"
    return _failed(stage, text, held, now, target)


def last_line() -> str:
    """The last update this device tried, for `runtime status`, or ''."""
    last = runtime_store.read_state().get("update")
    return f"update       {last.get('last')}: {last.get('detail', '')}" if isinstance(last, dict) and last.get("last") else ""


def watch(state: Path, stopping: Callable[[], bool], *, every: float = EVERY_S, steps: Steps | None = None) -> threading.Thread:
    """Look at the pool's builds every ``every`` seconds until ``stopping``, as long as the device's node lives."""
    def loop() -> None:
        while not stopping():
            slept = 0.0
            while slept < every and not stopping():
                time.sleep(0.25)
                slept += 0.25
            try:
                if not stopping():
                    update_once(state, steps=steps)
            except (OSError, ValueError, subprocess.SubprocessError, updates.UpdateError):
                continue

    thread = threading.Thread(target=loop, daemon=True, name="build-update")
    thread.start()
    return thread
