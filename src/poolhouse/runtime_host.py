"""Put the running host (the daemon Poolhouse starts) onto the runtime `poolhouse runtime ensure` selected.

The host only ever stops through its own launcher control, the job-preserving replacement `poolhouse --restart` asks for: it
drains requests, checkpoints jobs and closes its stores before it exits. Nothing here signals a process, so a store writer is
never killed; a host that cannot be replaced that way is reported and left running.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from poolhouse import jobs, runtime, runtime_identity, runtime_launchers, spawned
from poolhouse.fleet import daemon_control, daemon_service, handover, launch
from poolhouse.http import ServerError
from poolhouse.lock import Busy, only_one
from poolhouse.log import warn
from poolhouse.runtime_deploy import Outcome

RESTART_WAIT_S = handover.START_WAIT_S
POLL_S = 0.5
HEALTH_TRIES = 3
"""A loaded machine can miss one answer; nothing is declared not running on a single miss."""
OLD_HOST = ("this host predates graceful replacement and cannot be restarted from here: "
            "quit and reopen Poolhouse once; every later deploy restarts it by itself")


def _detach(module: str, argv: Sequence[str], *, log: Path) -> spawned.Child:
    return spawned.child_of(jobs.detach(module, argv, log=log, disclaimed=True))


def _health(port: int) -> dict | None:
    for attempt in range(HEALTH_TRIES):
        if attempt:
            time.sleep(POLL_S)
        if (said := launch.already_running(port)) is not None:
            return said
    return None


def line(said: dict | None, selected: str, port: int) -> str:
    """Where the host stands against the selected runtime, in a line for `runtime status` and the end of `ensure`. ``said`` is what the
    host answered on /health, or None. A host not on the selected runtime follows it by itself, when nothing is running (`following`
    is what it waits for); no one is asked to restart it."""
    if said is None:
        return f"host         not running on port {port}; the next start runs the selected runtime"
    commit = str(said.get("commit") or "")
    if selected and commit == selected:
        return f"host         {commit[:7]} on port {port}, the selected runtime"
    following = str(said.get("following") or "")
    return f"host         {commit[:7] or '?'} on port {port}" + (f"; {following}" if following else f"; the selected runtime is {selected[:7]}")


def status(port: int, root: Path) -> str:
    """`line` for the host of ``root`` on ``port``; one look, since a host that is slow to answer is not worth a status waiting for it. A
    port no host of this root holds is not asked."""
    chosen = runtime.available()
    said = launch.already_running(port) if daemon_control.controlled(root, port) else None
    return line(said, chosen.commit if chosen is not None else "", port)


class _Target(NamedTuple):
    commit: str
    prefix_digest: str
    previous: str = ""


def _ready(said: dict | None, target: _Target) -> bool:
    if said is None:
        return False
    generation = said.get("launcher_control")
    return (isinstance(generation, str) and re.fullmatch("[a-f0-9]{32}", generation) is not None
            and generation != target.previous and said.get("commit") == target.commit
            and said.get("runtime_prefix_digest") == target.prefix_digest and _as_poolhouse(said))


def _as_poolhouse(said: dict) -> bool:
    """Whether the host runs as the Poolhouse executable, where a Mac's installed software must (a host that predates it does not say)."""
    process = said.get("process")
    return not runtime_identity.applies() or (isinstance(process, dict) and process.get("bundle_id") == runtime_identity.BUNDLE_ID)


def _waited(port: int, target: _Target, wait_s: float, health: Callable[[int], dict | None],
            child: spawned.Child | None = None) -> bool:
    """Whether the host reports ``target`` within ``wait_s``; `spawned.StartFailed` when the restart process (``child``) ends
    first, however it ends, without the host having reported it (the process proves its successor before it ends)."""
    deadline = time.monotonic() + wait_s
    while True:
        said = health(port)
        if _ready(said, target):
            return True
        code = child.poll() if child is not None else None
        if code is not None:
            if _ready(health(port), target):
                return True
            raise spawned.StartFailed(spawned.explain(
                code, what="the restart of the host", log=runtime.directory() / "restart.log"), "exited")
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_S)


def _standing(port: int, said: dict | None) -> str:
    """What answers on the port, in words, for an outcome that did not end with the selected runtime answering."""
    if said is None:
        return f"NOTHING answers on port {port}"
    return f"port {port} is answered by commit {str(said.get('commit') or '?')[:7]}, host generation {str(said.get('launcher_control') or '?')[:7]}"


class Seams(NamedTuple):
    """What restart reaches outside itself for: the detached process it runs and the health probe it asks."""

    spawn: Callable[..., spawned.Child | None] = _detach
    health: Callable[[int], dict | None] = _health
    held: Callable[[int], bool] = launch.port_held
    unit: Callable[[int, Path], daemon_service.Service | None] = daemon_service.installed
    stop: Callable[..., dict] = daemon_control.request_replacement


@contextmanager
def released(port: int, root: Path, directory: Path, commit: str, *, seams: Seams | None = None) -> Iterator[None]:
    """Around a launcher swap: a host that holds a launcher of ``directory`` open is stopped at its job-preserving boundary for
    the swap and started again afterwards, whether or not the swap worked. A Windows host that has read its own launcher's
    metadata holds it until it exits. Any other case changes nothing, and the swap reports what it cannot replace."""
    seams = seams or Seams()
    running = seams.health(port) if runtime_launchers.held(directory) else None
    if running is None or not daemon_control.owns(root, port, running):
        yield
        return
    service = seams.unit(port, root)
    with handover.claim(root, port):
        try:
            try:
                seams.stop(root, port, running, commit, restart="preserve")
            except (daemon_control.ControlError, ServerError, OSError, ValueError) as why:
                warn(f"the running host holds a launcher open and could not be stopped: {why}")
            else:
                deadline = time.monotonic() + RESTART_WAIT_S   # its port frees first, its processes and their handles a moment later
                while (seams.held(port) or runtime_launchers.held(directory)) and time.monotonic() < deadline:
                    time.sleep(POLL_S)
            yield
        finally:
            if seams.health(port) is None and not seams.held(port):
                if service is None:
                    seams.spawn("poolhouse.fleet.launch", ["--no-browser", "--port", str(port), "--root", str(root)],
                                log=runtime.directory() / "restart.log")
                elif not service.start():
                    warn(f"could not ask {service.label} to start the host again")


def keep_running(port: int, root: Path, *, seams: Seams | None = None) -> str:
    """Have the service manager start the installed host of ``root`` when nothing answers or holds ``port``; what was done, in a
    line, or "" when it runs or none is installed. A logon unit fires only at logon, so a host that stopped stays stopped without this."""
    _spawn, health, held, unit, _stop = seams or Seams()
    service = unit(port, root)
    if service is None:
        return ""
    try:
        with only_one(daemon_control.claim_path(root, port), wait=False, note="starting the host"):
            # first, and whether or not the host runs: a task that stops on battery also ends with a person's result
            fixed = service.allow_battery()
            if health(port) is not None or held(port):
                return f"host         {service.label} now runs on battery too" if fixed else ""
            if not fixed and service.stopped_on_purpose():
                return f"host         {service.label} was ended by hand, so it is left stopped; `poolhouse runtime restart-host` starts it"
            said = "asked" if service.start() else "could not ask"
    except Busy:
        return ""   # a restart holds the claim: it starts the successor
    return f"host         was not running on port {port}; {said} {service.label} to start it"


def _started(commit: str, port: int, service: daemon_service.Service, wait_s: float,
             health: Callable[[int], dict | None]) -> Outcome:
    """Start the installed host that is not running, which runs the selected runtime (its launcher is the installed one)."""
    if wait_s <= 0:
        asked = service.start()
        return Outcome("restarting" if asked else "failed", commit, f"{'asked' if asked else 'could not ask'} {service.label} to start the host")
    try:
        said = daemon_service.hand_back(service, lambda: health(port))
    except spawned.StartFailed as exc:
        return Outcome("failed", commit, str(exc))
    if said is None:
        return Outcome("failed", commit, f"{service.label} refused to start the host")
    if said.get("commit") != commit:
        return Outcome("failed", commit, f"{service.label} started a host on another commit; {_standing(port, said)}")
    return Outcome("restarted", commit, f"{service.label} started the host on port {port}, which was not running")


def restart(port: int, root: Path, *, wait_s: float = RESTART_WAIT_S, force: bool = False,
            seams: Seams | None = None) -> Outcome:
    """Replace the host on `port` with one running the selected runtime, keeping its port and root.

    The replacement is a detached `poolhouse --restart` run by the selected runtime: it asks the old host to stop at the
    job-preserving boundary, waits for its port to free and starts the new host in the same place. With `wait_s` above 0
    this returns once a different launcher generation reports the exact selected commit and runtime prefix.
    """
    chosen = runtime.available()
    if chosen is None:
        return Outcome("failed", detail="no verified runtime is selected; run `poolhouse runtime ensure` first")
    spawn, health, held, unit, _stop = seams or Seams()
    running = health(port)
    if running is None and held(port):
        return Outcome("failed", chosen.commit, f"something holds port {port} and did not answer /health; retry shortly")
    if running is None and (service := unit(port, root)) is not None:
        with handover.claim(root, port):   # a restart in progress is between its two hosts
            if health(port) is None:
                return _started(chosen.commit, port, service, wait_s, health)
        running = health(port)
    if running is None:
        return Outcome("not-running", chosen.commit, f"nothing answers on port {port}; the next start runs the selected runtime")
    target = _Target(chosen.commit, hashlib.sha256(str(chosen.prefix.resolve()).encode()).hexdigest())
    if not force and _ready(running, target):
        return Outcome("current", chosen.commit, f"the host on port {port} already runs it")
    previous = running.get("launcher_control")
    if not isinstance(previous, str) or not re.fullmatch("[a-f0-9]{32}", previous):
        return Outcome("failed", chosen.commit, OLD_HOST)
    child = spawn("poolhouse.fleet.launch", ["--restart", "--no-browser", "--port", str(port), "--root", str(root)],
                  log=runtime.directory() / "restart.log")
    if wait_s <= 0:
        return Outcome("restarting", chosen.commit, f"replacing the host on port {port}; log: {runtime.directory() / 'restart.log'}")
    try:
        confirmed = _waited(port, target._replace(previous=previous), wait_s, health, child)
    except spawned.StartFailed as exc:
        return Outcome("failed", chosen.commit, f"{exc}; {_standing(port, health(port))}")
    if confirmed:
        return Outcome("restarted", chosen.commit, "; ".join(filter(None, [f"the host on port {port} runs it", runtime_identity.unbound_note(chosen, f"{runtime_launchers.directory() / 'poolhouse'} runtime ensure")])))
    return Outcome("failed", chosen.commit, f"the host on port {port} still runs its previous generation or has not confirmed the selected runtime after {wait_s:.0f}s; see restart.log; {_standing(port, health(port))}")
