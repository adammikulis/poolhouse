"""What the checkouts and the working state are in. It runs nothing from a repository and installs nothing; the one thing it makes is a session, ended at once, to ask another device about tests from a plain terminal.

`look_checkouts()` reads the repositories (hooks, working tree, branch, worktrees), the bench store and the managed llama.cpp builds;
`session_findings()` asks the node about the workspace session that runs this. Each is a `Finding`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from poolhouse import errors, hook_diagnostics, hookcheck, node_pool, optional
from poolhouse.board import place, session as board_session
from poolhouse.board.client import Client, Denied, NodeError
from poolhouse.board.terminal import terminal_id
from poolhouse.checks import Finding, show
from poolhouse.command import Group, flag
from poolhouse.home import state
from poolhouse.log import say
from poolhouse.serve.binary import child_env, managed_current, managed_named
from poolhouse.serve.build_platform import server_name
from poolhouse.serve.build_report import manifest_of
from poolhouse.serve.process import measuring, measuring_file
from poolhouse.testfarm.client import ShardError, Shards

__all__ = ["HOOKS", "STALE_BUILD_DAYS", "ahead_of", "bench_of", "builds_of",
           "hooks_of", "look_checkouts", "main", "pool_findings", "repositories", "session_findings", "status_of",
           "worktrees_of"]

STALE_BUILD_DAYS = 14
"""A managed llama.cpp older than this is noted."""

HOOKS = hookcheck.HOOKS
"""The git hooks a repository here installs, each when it ships one, from the directory it ships them in."""

_SHIPPED = ("scripts/hooks", "services/hooks")
_STAMP = re.compile(r"(\d{8}T\d{6})\.log$")


CHECKOUTS = "POOLHOUSE_CHECKOUTS"
"""The environment variable listing the checkouts to look at, `os.pathsep`-separated."""


def repositories(given: list[str] | None = None) -> list[Path]:
    """The checkouts to look at: those named, else those `CHECKOUTS` lists that are git
    repositories; none when neither names one. Each once, whatever path reached it."""
    listed = [p for p in os.environ.get(CHECKOUTS, "").split(os.pathsep) if p.strip()]
    wanted = [Path(p).expanduser().absolute() for p in given or listed]
    out: list[Path] = []
    for one in wanted:
        if not given and not (one.is_dir() and hookcheck.look(one, "rev-parse", "--show-toplevel")):
            continue
        if one.resolve() not in [p.resolve() for p in out]:
            out.append(one)
    return out


def _shipped_hooks(repo: Path) -> str:
    """Which directory this repository ships its hooks in, or '' when it ships none."""
    return next((d for d in _SHIPPED if (repo / d).is_dir()), "")


def _installed(hook: Path, shipped: str) -> bool:
    """A hook is installed when it *is* the shipped script -- a symlink into ``shipped``
    -- or execs it: the untracked wrapper a machine writes to hand the script its own
    database is as installed as the link is."""
    if not hook.exists() and not hook.is_symlink():
        return False
    if hook.is_symlink():
        return f"{shipped}/" in str(hook.readlink())
    try:
        return f"{shipped}/" in hook.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def hooks_of(repo: Path) -> Finding | None:
    """Whether the hooks the repository ships are the ones git will run."""
    shipped = _shipped_hooks(repo)
    if not shipped:
        return None
    if shipped == hookcheck.SCRIPTS:
        return _running_hooks(repo)
    common = hookcheck.look(repo, "rev-parse", "--git-common-dir") or ""
    hooks = Path(common) if Path(common).is_absolute() else repo / common
    missing = [h for h in HOOKS if (repo / shipped / h).exists() and not _installed(hooks / "hooks" / h, shipped)]
    installer = repo / "scripts" / "install-hooks.py"
    if installer.is_file():
        fix = [sys.executable, "scripts/install-hooks.py"]
    else:
        fix = ["ln", "-sf", *[f"../../{shipped}/{h}" for h in missing], ".git/hooks/"]
    return Finding(
        name=f"{repo.name}: hooks", good=not missing,
        said=("installed, from " + shipped) if not missing else
             "not installed: " + ", ".join(missing),
        fix=[] if not missing else fix, cwd=str(repo),
        note="" if not missing else
             f"git runs nothing from {shipped}/ until they are; a real name or a scrape "
             "goes into a commit unrefused")


def _running_hooks(repo: Path) -> Finding:
    """Whether git will run the hooks: hooks directory, hook files, repository config and guard scripts.

    A repair that edits the repository config is only written in the note, for a person to run.
    """
    problems = hookcheck.inspect(repo)
    installable = bool(problems) and all("install-hooks.py" in p.repair for p in problems)  # a chmod is not its work
    return Finding(
        name=f"{repo.name}: hooks", good=not problems,
        said=f"installed, from {hookcheck.SCRIPTS}" if not problems else "; ".join(p.what for p in problems),
        fix=[sys.executable, "scripts/install-hooks.py"] if installable else [], cwd=str(repo),
        note="; ".join(f"a person runs: {p.repair}" for p in problems if p.repair))


def status_of(repo: Path) -> Finding:
    """Clean, or what is not."""
    lines = [ln for ln in (hookcheck.look(repo, "status", "--porcelain", "--ignore-submodules=all", strip=False) or "").splitlines()
             if ln.strip()]
    paths = [ln[3:].strip() for ln in lines]
    shown = ", ".join(paths[:6]) + (f" ... ({len(paths)} in all)" if len(paths) > 6 else "")
    return Finding(name=f"{repo.name}: working tree", good=not lines,
                   said="clean" if not lines else f"{len(lines)} not committed: {shown}")


def ahead_of(repo: Path) -> Finding:
    """How far the branch is past its upstream. A note: nothing here pushes."""
    branch = hookcheck.look(repo, "rev-parse", "--abbrev-ref", "HEAD") or "?"
    upstream = hookcheck.look(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}") or ""
    if not upstream:
        return Finding(name=f"{repo.name}: branch", good=True,
                       said=f"{branch}, no upstream to compare with")
    count = hookcheck.look(repo, "rev-list", "--count", "@{u}..HEAD") or ""
    ahead = int(count) if count.isdigit() else 0
    return Finding(
        name=f"{repo.name}: branch", good=True,
        said=f"{branch} is {ahead} commit(s) ahead of {upstream}" if ahead else
             f"{branch} is in step with {upstream}",
        note="" if not ahead else "not pushed, and not pushed by this" + (
             " -- a push to poolhouse cuts a release" if repo.name == "poolhouse" else ""))


def worktrees_of(repo: Path) -> list[Finding]:
    """Every other worktree of this repository, and how far behind HEAD its pin is."""
    text = hookcheck.look(repo, "worktree", "list", "--porcelain") or ""
    if not text:
        return []
    blocks = [b for b in text.split("\n\n") if b.strip()]
    out: list[Finding] = []
    for block in blocks[1:]:              # the first is this checkout itself
        fields = dict(ln.split(" ", 1) for ln in block.splitlines() if " " in ln)
        where, commit = fields.get("worktree", "?"), fields.get("HEAD", "")
        behind = (hookcheck.look(repo, "rev-list", "--count", f"{commit}..HEAD") or "") if commit else ""
        n = int(behind) if behind.isdigit() else 0
        out.append(Finding(
            name=f"{repo.name}: worktree {Path(where).name}", good=True,
            said=f"stale: holds {commit[:7]}, {n} commit(s) behind HEAD" if n else
                 f"holds {commit[:7]}, at HEAD",
            note="" if not n else
                 f"pinned on purpose or forgotten: whatever it measures is measured "
                 f"without the {n} commit(s) since, at {where}"))
    return out


def _measuring(home: Path) -> Finding | None:
    """What is measuring on this machine, or what ran last, or None when neither.

    A record whose run has ended is what `python -m poolhouse.bench status` names the last run from
    and what `tail` finds its log through, so it is reported, never offered for deletion.
    """
    held = measuring(home)
    if held is not None:
        return Finding(name="bench: measuring", good=True,
                       said=f"pid {held.get('pid')} since {held.get('started') or '?'}: "
                            f"python -m poolhouse.bench {' '.join(held.get('argv') or ())}".rstrip())
    try:
        last = json.loads(measuring_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(last, dict):
        return None
    return Finding(
        name="bench: measuring", good=True,
        said="nothing is measuring",
        note=f"the last was python -m poolhouse.bench {' '.join(last.get('argv') or ())}, started "
             f"{last.get('started') or '?'}"
             + (f" and ended {last['ended']}" if last.get("ended") else
                f", and pid {last.get('pid')} is gone"))


def _newest_run_at(store: Path) -> tuple[float, int]:
    """When the newest kept run was written, as epoch seconds, and how many there are."""
    kept = optional.module("poolhouse.bench").runs(store) if store.exists() else []
    at = 0.0
    for one in kept:
        try:
            at = max(at, time.mktime(time.strptime(str(one.get("at", "")), "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            continue
    return at, len(kept)


def _started(log: Path) -> float:
    """When a log began, from the stamp ``detach`` puts in its name; its mtime otherwise."""
    found = _STAMP.search(log.name)
    if found:
        try:
            return time.mktime(time.strptime(found.group(1), "%Y%m%dT%H%M%S"))
        except ValueError:
            pass
    return log.stat().st_mtime


def bench_of(home: Path) -> list[Finding]:
    """The bench store under ``home``: empty runs, a dead lock, a log with no run."""
    out: list[Finding] = []
    bench = optional.load("poolhouse.bench")
    if bench is None or not home.is_dir():
        return out
    store = home / "runs.ladybug"
    try:
        hollow = bench.empties(store)
    except Exception as exc:  # noqa: BLE001
        out.append(Finding(name="bench: runs", good=False, said=f"{store} did not open: {exc}"))
        return out
    if hollow:
        out.append(Finding(
            name="bench: runs", good=False,
            said=f"{len(hollow)} run(s) read back as nothing: "
                 + ", ".join(hollow[:3]) + (" ..." if len(hollow) > 3 else ""),
            fix=[sys.executable, "-m", "poolhouse.bench", "forget", "--empty", "--kept", str(store)],
            note="each was a measurement that saved a row of dashes; the table skips them "
                 "and says nothing about why"))

    held = measuring(home)
    running = _measuring(home)
    if running is not None:
        out.append(running)
    live_log = str((held or {}).get("log") or "")

    logs = sorted((home / "logs").glob("*.log"), key=_started) if (home / "logs").is_dir() else []
    newest, count = _newest_run_at(store)
    died = [lg for lg in logs if _started(lg) > newest and str(lg) != live_log]
    if died:
        out.append(Finding(
            name="bench: logs", good=False,
            said=f"{len(died)} log(s) newer than the newest kept run, with no run kept: "
                 + ", ".join(lg.name for lg in died[-3:]),
            note="a measurement that started and kept nothing died before saving -- its "
                 "last lines say where; python -m poolhouse.bench tail reads the latest"))
    elif logs or count:
        out.append(Finding(name="bench: logs", good=True,
                           said=f"{count} run(s) kept; every log has one"))
    return out


def _answers_help(binary: Path) -> bool:
    try:
        got = subprocess.run([str(binary), "--help"], capture_output=True, text=True,
                             timeout=30, env=child_env(binary))
    except Exception:  # noqa: BLE001
        return False
    return got.returncode == 0 and "usage" in (got.stdout + got.stderr).lower()


def _days_old(build_dir: Path) -> int | None:
    built = str(manifest_of(build_dir).get("built_at", ""))
    try:
        then = datetime.fromisoformat(built)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return (datetime.now(UTC) - then).days


def builds_of(current: Path, named: Path, *, stale_days: int = STALE_BUILD_DAYS) -> list[Finding]:
    """``current`` answers ``--help`` and is not stale; the named builds beside it."""
    out: list[Finding] = []
    server = current / server_name()
    if not (current.is_symlink() or current.exists()):
        out.append(Finding(name="llama.cpp: current", good=False,
                           said="not built yet", fix=["poolhouse", "serve", "build"],
                           note="serving falls back to whatever llama-server is on PATH, "
                                "which lags master by an architecture or two"))
    elif not _answers_help(server):
        out.append(Finding(name="llama.cpp: current", good=False,
                           said=f"{server} does not answer --help",
                           fix=["poolhouse", "serve", "build"],
                           note="the link is there and the binary behind it is not, or "
                                "cannot load: it will fail the same way at serve time"))
    else:
        commit = manifest_of(current).get("commit", "?")
        age = _days_old(current)
        stale = age is not None and age >= stale_days
        out.append(Finding(
            name="llama.cpp: current", good=not stale,
            said=f"{commit}, " + (f"{age}d old" if age is not None else "age unknown")
                 + ", answers --help",
            fix=["poolhouse", "serve", "build"] if stale else [],
            note="" if not stale else
                 f"older than {stale_days} days; master has gained an architecture or two "
                 "since, and a model in one of them exits saying only 'unknown model "
                 "architecture'"))
    if named.is_dir():
        kept = [(p.name, p) for p in sorted(named.iterdir())
                if (p.is_symlink() or p.is_dir()) and (p / server_name()).exists()]
        if kept:
            out.append(Finding(
                name="llama.cpp: named builds", good=True,
                said=", ".join(f"{n} ({manifest_of(p).get('commit', '?')})" for n, p in kept),
                note="beside current, not replacing it -- poolhouse serve up --build NAME "
                     "selects one"))
    return out


def look_checkouts(repos: list[Path] | None = None, *, bench_home: Path | None = None,
                   current: Path | None = None, named: Path | None = None) -> list[Finding]:
    """The repositories and the working state, without changing a thing: hooks, the
    working tree, the branch, worktrees, the bench store and the managed llama.cpp builds."""
    out: list[Finding] = []
    repos = repositories(None) if repos is None else repos
    for repo in repos:
        if not hookcheck.look(repo, "rev-parse", "--show-toplevel"):
            out.append(Finding(name=f"{repo.name}: repository", good=False,
                               said=f"{repo} is not a git repository"))
            continue
        hooks = hooks_of(repo)
        if hooks is not None:
            out.append(hooks)
        out.append(status_of(repo))
        out.append(ahead_of(repo))
        out.extend(worktrees_of(repo))
    out.extend(bench_of(state("bench") if bench_home is None else bench_home))
    out.extend(builds_of(managed_current() if current is None else current,
                         managed_named() if named is None else named))
    return out


def session_findings() -> list[Finding]:
    """Whether the node accepts the token of the workspace session that runs this, and the board's logs are whole."""
    try:
        session = board_session.connect()
        damaged = session.status()["damaged"]
    except (errors.Error, OSError, ValueError) as exc:
        return [Finding(name="session: token", good=False, said=str(exc))]
    return [Finding(name="session: token", good=True, said=f"the node accepts this session's token as {session.name}"),
            Finding(name="session: board logs", good=not damaged, said="damaged" if damaged else "whole",
                    fix=["poolhouse-workspace", "status"] if damaged else [])]


def pool_findings(pool: dict | None) -> list[Finding]:
    """Whether this device and the others of its pool work together: joined, the same build, reached, takes tests, this project shared.
    What could not be checked is never ok."""
    if pool is None:
        return [Finding(name="pool", good=False, said="not checked: no node answers on this device",
                        fix=["poolhouse", "runtime", "ensure"])]
    others = [r for r in node_pool.rows(pool) if r["state"] != "this machine"]
    if not others:
        join = "to join one: `poolhouse pool add-device` there, then `poolhouse pool join CODE --host ADDRESS` here"
        return [Finding(name="pool: joined", good=True, said="no other device", note=join), *node_pool.build_findings(pool)]
    joined = Finding(name="pool: joined", good=True, said="with " + ", ".join(r["name"] for r in others))
    return [joined, *node_pool.build_findings(pool), *node_pool.reach_findings(pool), *_test_findings(others), *_shared_findings(others)]


def _shards() -> tuple[Shards, Callable[[], object]]:
    """This session's shard calls and nothing to undo, else (the node answers only a session, and a plain terminal has none) those of a
    session this command registers on the device's board, with what ends it."""
    try:
        return Shards(), lambda: None
    except Denied:
        client = Client()
        token = client.call("register", place.DEVICE, "", model="", harness="doctor", session=f"doctor-{terminal_id()}")["token"]
        session = board_session.Session(client, place.DEVICE, str(token), "")
        return Shards(session), lambda: session.retire(reason="done")


def _test_findings(others: list[dict]) -> list[Finding]:
    """Whether each other device takes this one's tests, in its own words when it does not."""
    out = []
    for row in others:
        name = row["name"]
        if row["reach"] == "none":
            out.append(Finding(name=f"tests: {name}", good=False, said=f"not checked: {name} is not reached",
                               note=f"start Poolhouse on {name} with `poolhouse runtime ensure`, then run `poolhouse doctor pool` again"))
            continue
        try:
            shards, done = _shards()
            try:
                said = shards.capability(row["fingerprint"])
            finally:
                done()
        except (ShardError, errors.Error, NodeError, OSError, ValueError) as exc:
            said = {"accepts": False, "reason": f"not checked: {exc}"}
        takes = bool(said.get("accepts"))
        why = "takes them" if takes else str(said.get("reason", "does not take them"))
        out.append(Finding(name=f"tests: {name}", good=takes, said=why, note="" if takes else _tests_note(name, why)))
    return out


def _tests_note(name: str, reason: str) -> str:
    """What to do about a device that does not take tests, by why: a newer build changes nothing about its test environment."""
    if reason.startswith("preparing:"):
        return "run `poolhouse doctor pool` again in a few minutes"
    if reason.startswith("the test environment"):   # `fleet.shard_runner`: the reason names what that device lacks
        return f"put right on {name} what it says, then run `poolhouse doctor pool` again"
    return f"on {name} run `poolhouse runtime update`, then `poolhouse doctor pool` there"


def _shared_findings(others: list[dict]) -> list[Finding]:
    """Whether the board of the project this runs in is one this device and each other keep the same: only then do messages
    about the project cross. A board nobody has written to lately is as shared as a busy one."""
    try:
        board = place.existing(Client(), Path.cwd())
    except (errors.Error, NodeError, OSError, ValueError) as exc:
        return [Finding(name="project: shared", good=False, said=f"not checked: {exc}", note="run this inside a project's folder")]
    out = []
    for row in others:
        name, held = f"project: shared with {row['name']}", row["boards"]
        if row["reach"] == "none":
            out.append(Finding(name=name, good=False, said=f"not checked: {row['name']} is not reached"))
        elif held is None:
            out.append(Finding(name=name, good=False, said="not checked: this device has not synced with it yet",
                               note="run `poolhouse doctor pool` again in a minute; if it still says this, run `poolhouse runtime update`"))
        elif board in held:
            out.append(Finding(name=name, good=True, said=f"board {board} is kept the same on both"))
        else:
            out.append(Finding(name=name, good=False, said=f"not shared: board {board} stays on this device, so messages about "
                               "this project do not cross",
                               note=f"to share it, run `poolhouse project share {row['name']}` in this folder, then `poolhouse project join` "
                                    f"in the checkout on {row['name']}"))
    return out


def _findings(args) -> int:
    if args.action == "hooks":
        return hook_diagnostics.inspect(args)
    if args.action == "session":
        findings = session_findings()
        show(findings)
        return 0 if all(f.good for f in findings) else 1
    if args.action == "pool":
        findings = pool_findings(node_pool.status())
        show(findings)
        return 0 if all(f.good for f in findings) else 1
    say("poolhouse: the repositories and the working state\n")
    pool = node_pool.status()
    findings = pool_findings(pool) + look_checkouts(
        repositories(args.repo) if args.repo else None,
        bench_home=Path(args.bench_home).expanduser() if args.bench_home else None)
    show(findings)
    return 0 if all(f.good for f in findings) else 1


COMMAND = Group(
    "poolhouse doctor",
    "Check what poolhouse setup does not: the checkouts (hooks, working tree, branch, "
    "worktrees), the bench store (empty runs, a dead lock, a log "
    "with no run) and the managed llama.cpp. Shows the fix for what has one and runs none; never pushes.",
    options=[flag("action", nargs="?", choices=("hooks", "session", "pool"),
                  help="hooks: inspect local hook failures; session: check the workspace session that runs this; "
                       "pool: check that this device and the others of its pool work together"),
             flag("id", nargs="?", help="hook diagnostic ID; omitted lists recent failures"),
             flag("--repo", action="append", metavar="PATH",
                  help="a checkout to look at; may repeat. Default: those "
                       f"${CHECKOUTS} lists, separated by {os.pathsep!r}"),
             flag("--bench-home", metavar="PATH",
                  help="the bench's home (default: where python -m poolhouse.bench keeps its store)")],
    run=_findings,
    epilog="poolhouse doctor hooks [ID] inspects local hook failures, first occurrence, "
           "checkout branch and installed runtime revision. poolhouse doctor session checks "
           "whether the node accepts this session's token and the board's logs are whole. "
           "poolhouse doctor pool checks the other devices: joined, build, reach, tests and this project's sharing. "
           "From a terminal with no agent session it registers one on the device's board to ask about tests, and ends it.")


main = COMMAND.run


if __name__ == "__main__":
    raise SystemExit(main())
