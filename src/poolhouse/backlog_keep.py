"""What keeps the backlog runner working with no session open: its own session on the board, the code it runs, the model server it asks the broker
for, what it tells a live lead, and the start of a runner where one is wanted and none runs.

Nothing here decides anything a lead decides. A release records what may run and who leads it (`poolhouse.backlog_cli`); a grade decides the work
(`poolhouse.backlog_ledger.graded`). The runner's own session is the board parent of the agents it starts, so a run outlives the session that
released it, and an agent's question waits in that session's inbox until its own wait is over (`poolhouse.lead_bridge.NO_ANSWER`). That session
grades nothing and reviews nothing: a grade comes from a live main session of its own (`poolhouse.job_cli`).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import (
    agent_job_record,
    backlog_ledger,
    files,
    hub,
    modelid,
    node_health,
    paths,
    runtime,
    runtime_git,
)
from poolhouse.board import place, session as sessions
from poolhouse.board.client import Client, NodeError
from poolhouse.errors import Denied
from poolhouse.lock import Busy
from poolhouse.log import say
from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission, holding, public, suggest
from poolhouse.serve.matching import model_matches

__all__ = ["HARNESS", "LOW", "Teller", "code", "keep", "notices", "own_hold", "reexec", "runner_session", "serve", "unserve",
           "wanted", "window"]

HARNESS = agent_job_record.SPECS_HARNESS
"""The harness the runner's own session is registered under, which is how a grade and a notice tell it from a lead."""
LOW = 2
"""Jobs left to start at or below which a live lead is told to write more."""
KEEP_S = 60.0
"""Seconds between looks of `keep` for a runner that is wanted and not running."""
SERVED = "served.json"
JOB_MODEL = modelid.STANDARD_MODEL
"""The model jobs are written for: any quant of it a server holds."""
JOB_SERVE = {"model": modelid.STANDARD_BUILD, "context": 1_048_576, "parallel": 1, "ahead": 2}
"""What the runner asks the broker for when no server of `JOB_MODEL` was seen up: the owner's choice of quant, the model's whole window in one slot and
the multi-token head two tokens ahead (the cache types stay `kvtype.DEFAULT_KV_CACHE`, q8_0, and the n-gram table stays mapped from disk, as for any model).
A device that cannot hold this is asked for what it can (`shape`)."""


HOLD_IDLE_S = 15 * 60.0
"""How long the runner's own server may go unused before its holder gives it back by itself: a runner that ended or is held leaves nothing up."""
NOTICE_KIND = "task"


def shape() -> dict[str, Any] | None:
    """`JOB_SERVE` as this device can hold it, or None with no quant of `JOB_MODEL` installed that it holds: the owner's quant when it is installed
    and fits, else the largest installed quant that does, with the longest context up to `JOB_SERVE`'s that the memory holds."""
    others = sorted(hub.installed_find(JOB_MODEL, hub.discover(formats=("gguf",))), key=lambda one: one.size_bytes, reverse=True)
    for name in dict.fromkeys([str(JOB_SERVE["model"]), *(one.filename for one in others)]):
        path = hub.located(name)
        if not path:
            continue
        try:
            fit = suggest.largest_fit(path)
        except (OSError, ValueError):
            if name != JOB_SERVE["model"]:
                continue
            return dict(JOB_SERVE)   # a header nothing can size: ask for the owner's shape and let the broker decide
        if fit.verdict != "red" and fit.context > 0:
            return {**JOB_SERVE, "model": name, "context": min(int(JOB_SERVE["context"]), fit.context)}
    return None


def window() -> int:
    """The tokens one slot of the job model holds: the real window of the server of it that is up (the largest slot, which the runner takes), else
    the window the runner asks the broker for (`shape`). A job is sized, and a run judged, by this and never by a number of its own."""
    held = [int(entry.get("context") or 0) // max(1, int(entry.get("parallel") or 1)) for entry in recorded_servers().values()
            if not entry.get("embedding") and model_matches(str(entry.get("model") or ""), JOB_MODEL) and admission.live(entry)]
    if held:
        return max(held)
    asked = shape() or JOB_SERVE
    return int(asked["context"]) // max(1, int(asked["parallel"]))


def code() -> str:
    """What code this process would run if it started now: the runtime `poolhouse runtime ensure` selected, or the commit of the source checkout
    it runs from. A runner whose answer has changed since it started runs old code."""
    source = paths.source_checkout()
    if source is not None:   # git reads a packed ref and a worktree's `.git` file as any checkout holds them
        done = runtime_git.run(source, "rev-parse", "--verify", "HEAD", env=runtime_git.environment(account=True), timeout=10)
        if done.returncode not in (124, 127):   # a git that stalled or could not start says nothing of the code
            return f"source {done.stdout.strip() or done.stderr.strip()}"
    return f"runtime {runtime.selection_prefix() or sys.prefix}"


def reexec() -> None:
    """Run this process again on the code `code` names, with the same arguments and process id: the selected runtime when it is another, else
    the same interpreter, which reads the source again."""
    if not runtime.forward("poolhouse.job_cli", sys.argv[1:]):
        os.execv(sys.executable, sys.orig_argv)   # noqa: S606 - the same interpreter and arguments this process was started with


def runner_session(release: dict[str, Any], root: Path, cache: dict[str, sessions.Session]) -> sessions.Session:
    """The runner's own main session on the board of ``release``, registered from this process and kept in ``cache``. The node gives a session
    whose process tree ended to the one that registers it again, so a runner started again keeps its name."""
    board = str(release.get("board") or "")
    if board in cache:
        return cache[board]
    client = Client(node_health.default_state())
    native = sessions.Native("", HARNESS, f"{HARNESS}-{hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:12]}")
    made = sessions.register(client, board or place.at_path(client, root), native)
    cache[board] = sessions.Session(client, made.board, made.token, made.name)
    return cache[board]


def _served_file() -> Path:
    return backlog_ledger.folder() / SERVED


def serve() -> str:
    """Ask this device's broker for a server of the job model in the owner's shape as this device holds it (`shape`, whatever was seen up),
    held under a lease of the runner's that the runner gives back when someone else waits (`unserve`). The broker admits it against the device's
    memory and queues it when memory is short; it is the one server start, never a second compute job. The hold is the runner's alone
    (`holding.Terms.sole`): a `poolhouse serve up` of the same shape takes a hold of its own, which the runner giving back leaves up. What came of
    it; with the job model not installed, one sentence saying so, and nothing is downloaded or asked."""
    asked = shape()
    if not asked:
        return f"the job model is not installed in a size this device holds: {JOB_SERVE['model']}"
    terms = holding.Terms(wait_s=600.0, wait=False, idle_s=HOLD_IDLE_S, sole=True,
                          reason="the backlog runner: a job is ready and nobody else asks for the device")
    made = public.held(str(asked["model"]), (int(asked.get("context") or 0), int(asked.get("parallel") or 0)), terms,
                       ahead=int(asked.get("ahead") or 0) or None)
    files.write_json(_served_file(), {**files.read_json(_served_file(), {}), "hold": made.lease})   # `Served.lease` is the hold's own id
    return f"asked the broker for {made.model}: {made.state}"


def _kept_hold() -> str:
    kept = files.read_json(_served_file(), {})
    return str(kept.get("hold") or "") if isinstance(kept, dict) else ""


def own_hold() -> holding.Hold | None:
    """The hold `serve` took, while its holder runs: its own ``id`` (which `unserve` gives back), its holder's ``pid`` (what the broker's queue
    and claims name it by) and, once granted, the broker's ``lease``. None for none; a hold whose holder has ended is forgotten."""
    ident = _kept_hold()
    found = next((each for each in holding.holds() if each.id == ident), None) if ident else None
    if ident and found is None:
        files.write_json(_served_file(), {**files.read_json(_served_file(), {}), "hold": ""})
    return found


def unserve() -> str:
    """Give back the hold `serve` took, so whoever waits for the device has it; empty when the runner holds none."""
    ident = _kept_hold()
    if not ident:
        return ""
    public.down(ident)
    files.write_json(_served_file(), {**files.read_json(_served_file(), {}), "hold": ""})
    return f"gave back its hold {ident}"


def _leads(session: Any) -> list[str]:
    """The live main sessions of the runner's board, the runner's own aside: whoever may grade, review and land the work."""
    return [each.name for each in session.agents() if not each.parent and not each.retired and each.harness != HARNESS and each.name != session.name]


def notices(listing: dict[str, Any], needs: list[str]) -> dict[str, str]:
    """What a live lead is to be told about the jobs of ``listing``, by a key that changes when the news does: each thing that waits for a
    lead, and a queue that has run low."""
    told = {hashlib.sha256(line.encode()).hexdigest()[:16]: line for line in needs}
    left = [row["id"] for row in listing.get("jobs", []) if row.get("state") in ("ready", "waiting", "running", "unreleased")]
    if len(left) <= LOW and not listing.get("held"):
        told[f"low {','.join(sorted(left))}"] = (f"the job queue is low: {len(left)} job(s) left to run ({', '.join(left) or 'none'}). Write the "
                                                 "next jobs from HANDOFF.md (docs/jobs/README.md); landed by a reviewed pull request, they run "
                                                 "without another release")
    return told


class Teller:
    """Tells each live lead of the runner's board, once, what waits for a lead; a lead that comes later is told what still waits."""

    def __init__(self, session: Callable[[], Any]) -> None:
        self.session = session
        self.told: dict[str, set[str]] = {}

    def tell(self, news: dict[str, str]) -> list[str]:
        """Send each of ``news`` to every live lead not yet told it; the leads told."""
        if not news:
            return []
        with contextlib.suppress(Denied, NodeError, OSError, ValueError):
            own = self.session()
            reached = []
            for lead in _leads(own):
                seen = self.told.setdefault(lead, set())
                fresh = [key for key in news if key not in seen]
                if not fresh:
                    continue
                body = "\n\n".join(news[key] for key in fresh)
                own.post(lead, NOTICE_KIND, f"[from the backlog runner]\n{body}", subject="backlog jobs")
                seen.update(fresh)
                reached.append(lead)
            for lead in set(self.told) - set(_leads(own)):
                del self.told[lead]   # a lead that ended is forgotten, so one of that name is told afresh
            return reached
        return []


def wanted() -> tuple[Path, str] | None:
    """The project whose runner should run on this device and why, or None: the latest release of a project that still has its backlog and
    is not held by a lead. A runner that is held (`backlog hold`) waits for its next release, not for a person."""
    best: tuple[float, Path] | None = None
    for path in backlog_ledger.folder().glob("*.json"):
        found = files.read_json(path, {})
        if not isinstance(found, dict) or found.get("version") != backlog_ledger.VERSION or not found.get("release") or found.get("hold"):
            continue
        project = Path(str(found.get("project") or ""))
        at = float((found["release"] or {}).get("at") or 0)
        if (project / "HANDOFF.md").is_file() and (best is None or at > best[0]):
            best = (at, project)
    return (best[1], "released") if best else None


def keep(*, start: Callable[[Path], object] | None = None, every: float = KEEP_S, rounds: int = 0) -> threading.Thread:
    """Start, from the device's own long-lived host, a look every ``every`` seconds for a runner that is wanted (`wanted`) and not running, and
    start it detached: after a reboot, an update of the host or the end of every session, the runner comes back by itself."""
    def begin(project: Path) -> object:
        return backlog_ledger.start_runner(project, [], log=backlog_ledger.folder() / "runner.log", same_interpreter=False)

    def loop() -> None:
        seen = 0
        while not rounds or seen < rounds:
            seen += 1
            with contextlib.suppress(OSError, ValueError, RuntimeError, Busy):
                if (found := wanted()) and not backlog_ledger.runner_running():
                    (start or begin)(found[0])
                    say(f"  started the backlog runner for {found[0]}")
            time.sleep(every)

    thread = threading.Thread(target=loop, daemon=True, name="backlog-keep")
    thread.start()
    return thread
