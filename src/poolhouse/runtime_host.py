"""Put the running host (the daemon Poolhouse starts) onto the runtime `poolhouse runtime ensure` selected.

The host only ever stops through its own launcher control, the job-preserving replacement `poolhouse --restart` asks for: it
drains requests, checkpoints jobs and closes its stores before it exits. Nothing here signals a process, so a store writer is
never killed; a host that cannot be replaced that way is reported and left running.
"""

from __future__ import annotations

import hashlib
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from poolhouse import jobs, runtime, runtime_identity, runtime_launchers, spawned
from poolhouse.fleet import daemon_control, daemon_service, handover, launch
from poolhouse.fleet.autostart_guard import LOCK_NAME
from poolhouse.fleet.autostart_manifest import ROLE_INFO
from poolhouse.http import ServerError
from poolhouse.lock import Busy, held_by, only_one
from poolhouse.log import warn
from poolhouse.runtime_deploy import Outcome

RESTART_WAIT_S = handover.START_WAIT_S
POLL_S = 0.5
HEALTH_TRIES = 3
LEAVING_S = 60.0
HOST_LAUNCHER = f"{ROLE_INFO[daemon_service.ROLE]['launcher']}.exe"
"""A loaded machine can miss one answer; nothing is declared not running on a single miss."""
OLD_HOST = ("this host predates graceful replacement and cannot be restarted from here: "
            "quit and reopen Poolhouse once; every later deploy restarts it by itself")


def _detach(module: str, argv: Sequence[str], *, log: Path) -> spawned.Child:
    return spawned.child_of(jobs.detach(module, argv, log=log, disclaimed=True))


def _guard(argv: Sequence[str]) -> None:
    """Run `revive` in a process of its own, on this interpreter and source: the selected runtime may be older than this code."""
    jobs.detach("poolhouse.runtime_host", argv, log=runtime.directory() / "restart.log", same_interpreter=True, disclaimed=True)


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
    port no host of this root holds is not asked. A host that holds the root's lock and gives no answer runs, and is said to."""
    chosen = runtime.available()
    said = launch.already_running(port) if daemon_control.controlled(root, port) else None
    if said is None and (holder := held_by(root / LOCK_NAME)):
        return f"host         running but not answering on port {port} ({holder})"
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
    guard: Callable[[Sequence[str]], None] = _guard


def _bring_up(port: int, root: Path, seams: Seams) -> bool:
    """Start the host of ``root`` and see it answer: through its unit, which is asked again while it does not, else directly."""
    if seams.health(port) is not None or seams.held(port):
        return True
    service = seams.unit(port, root)
    if service is not None:
        if service.stopped_on_purpose():
            warn(f"{service.label} was ended or disabled by hand, so the host is left stopped")
            return False
        try:
            if daemon_service.hand_back(service, lambda: seams.health(port)) is not None:
                return True
        except spawned.StartFailed as why:
            warn(str(why))
            if why.kind == "timeout":
                return False   # it runs and may still answer; a second host would be worse
    child = seams.spawn("poolhouse.cli.daemon", ["--port", str(port), "--root", str(root)],
                        log=runtime.directory() / "restart.log")
    deadline = time.monotonic() + RESTART_WAIT_S
    while seams.health(port) is None:
        if (child is not None and child.poll() is not None) or time.monotonic() >= deadline:
            warn(f"NOTHING answers on port {port}; see {runtime.directory() / 'restart.log'}")
            return False
        time.sleep(POLL_S)
    return True


def revive(port: int, root: Path, directory: Path, stopping: str, *, seams: Seams | None = None) -> bool:
    """What is left to do when a swap that stopped the host was itself killed: once its claim is free, put back a missing launcher,
    give the host of generation ``stopping`` time to leave, and start one unless it stayed or a successor already answers."""
    seams = seams or Seams()
    with handover.claim(root, port):
        runtime_launchers.repair(directory)
        deadline = time.monotonic() + LEAVING_S
        while time.monotonic() < deadline:
            said = seams.health(port)
            if (said or {}).get("launcher_control") != stopping and (said is not None or not seams.held(port)):
                break
            time.sleep(POLL_S)
        return _bring_up(port, root, seams)


@contextmanager
def released(port: int, root: Path, directory: Path, commit: str, *, seams: Seams | None = None) -> Iterator[None]:
    """Around a launcher swap: a host that holds its own launcher in ``directory`` open is stopped at its job-preserving boundary
    for the swap, and seen to answer again afterwards, whether or not the swap worked; `revive` does that when this process is
    killed. A Windows host of an earlier build holds the file until it exits. With any other launcher held the swap fails
    whatever the host does, so nothing is stopped and the swap reports it."""
    seams = seams or Seams()
    held = runtime_launchers.held(directory)
    running = seams.health(port) if held == [HOST_LAUNCHER] else None
    if running is None or not daemon_control.owns(root, port, running):
        if held:
            warn(f"held open by a running process: {', '.join(held)}")
        yield
        return
    with handover.claim(root, port):
        seams.guard([str(port), str(root), str(directory), str(running.get("launcher_control"))])
        try:
            try:
                seams.stop(root, port, running, commit, restart="preserve")
            except (daemon_control.ControlError, ServerError, OSError, ValueError) as why:
                warn(f"the running host holds its launcher open and could not be stopped: {why}")
            else:
                deadline = time.monotonic() + RESTART_WAIT_S   # its port frees first, its processes and their handles a moment later
                while (seams.held(port) or runtime_launchers.held(directory)) and time.monotonic() < deadline:
                    time.sleep(POLL_S)
            yield
        finally:
            _bring_up(port, root, seams)


def keep_running(port: int, root: Path, *, seams: Seams | None = None) -> str:
    """Have the service manager start the installed host of ``root`` when nothing answers or holds ``port``; what was done, in a
    line, or "" when it runs or none is installed. A logon unit fires only at logon, so a host that stopped stays stopped without this."""
    _spawn, health, held, unit = (seams or Seams())[:4]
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
                return f"host         {service.label} was ended or disabled by hand, so it is left stopped; `poolhouse runtime restart-host` starts it"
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
    spawn, health, held, unit = (seams or Seams())[:4]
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


if __name__ == "__main__":
    _port, _root, _directory, _stopping = sys.argv[1:]
    raise SystemExit(0 if revive(int(_port), Path(_root), Path(_directory), _stopping) else 1)
