"""Keep this process on the runtime selected for the machine: when it is behind and nothing is running, restart onto it."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from poolhouse import runtime, runtime_git
from poolhouse.asked import PEEK_S, Asked
from poolhouse.lock import Busy
from poolhouse.paths import repo_root
from poolhouse.platform import detached_kwargs, reap_in_background

from .measuring import installed_commit
from .runtime_wheel import source_checkout

__all__ = [
    "checkout_here",
    "current_version",
    "follow_runtime",
    "hand_to_setup",
    "in_the_way",
    "note",
    "quiet",
    "relaunch",
    "restart_after_update",
    "running_path",
    "selected_commit",
    "state",
]


def current_version() -> str:
    """The running version, or empty when there is no way to tell."""
    from importlib.metadata import PackageNotFoundError, version

    with contextlib.suppress(PackageNotFoundError, LookupError):
        return version("poolhouse")
    told = os.environ.get("POOLHOUSE_VERSION", "").strip()
    if told:
        return told
    return _version_in_source() or ""


def _version_in_source() -> str:
    """The version in this checkout, when running from one rather than an install."""
    for parent in Path(__file__).resolve().parents:
        found = parent / "pyproject.toml"
        if not found.is_file():
            continue
        for line in found.read_text().splitlines():
            if line.startswith("version"):
                _, _, value = line.partition("=")
                value, _, _ = value.partition("#")
                return value.strip().strip('"').strip("'")
    return ""


def running_path() -> Path | None:
    """The app or binary currently executing, when it is a bundle."""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    for parent in exe.parents:
        if parent.suffix == ".app":
            return parent
    return exe


_SETUP: list[Path] = []
"""The Windows installer an update downloaded, which the next `relaunch` runs in place of the program (`releases.install`)."""


def hand_to_setup(setup: Path) -> None:
    """Have the next `relaunch` run ``setup``, the installer that replaces this copy and the window installed with it."""
    _SETUP[:] = [setup]


def relaunch(*, delay_s: float = 1.5, stop: bool = True) -> bool:
    """Start the replaced copy and stop this one. False when this is not a bundle.

    The wait is so an answer already being written reaches the browser first. What is started unpacks for itself: the folder
    this process runs from goes when it exits.
    """
    target = running_path()
    if target is None:
        return False

    def go() -> None:
        time.sleep(delay_s)
        fresh = {**runtime.environment(), "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        try:
            if _SETUP:
                # its hooks end this daemon; /UPDATE keeps the shortcuts and settings, /R reopens the window, which starts the daemon
                reap_in_background(subprocess.Popen([str(_SETUP[0]), "/S", "/UPDATE", "/R"], env=fresh, **detached_kwargs()))
            elif target.suffix == ".app":
                reap_in_background(subprocess.Popen(["open", "-n", str(target)]))
            else:
                reap_in_background(subprocess.Popen([str(target)], env=fresh, **detached_kwargs()))
        finally:
            if stop:
                os._exit(0)

    threading.Thread(target=go, daemon=True, name="relaunch").start()
    return True


# -- what an update must never walk over ------------------------------------------------
def in_the_way(*, jobs: Callable[[], bool] | None = None,
               measuring: Callable[[], bool] | None = None,
               leases: Callable[[], bool] | None = None,
               models: str = "a model is loaded") -> str:
    """Why an update has to wait, or "" when nothing is in its way.

    Three things, and any one of them is enough: a training job, a benchmark measuring
    (the same lock ``python -m poolhouse.bench status`` reads, so a run somebody started at the
    keyboard counts), and a model server this machine holds a lease on. Replacing the code
    under any of them turns a measurement into a mixture of two builds, or drops a served
    model mid-answer. A check that raises counts as busy: not being able to tell is not a
    reason to go ahead. ``models`` is how the third is worded when ``leases`` means less than a
    model being loaded (a restart that leaves model servers running waits only for one answering).
    """
    for why, look in (("a job is running", jobs),
                      ("a benchmark is measuring", measuring),
                      (models, leases)):
        if look is None:
            continue
        try:
            if look():
                return why
        except Exception:                             # noqa: BLE001
            return f"could not tell whether {why}"
    return ""


def quiet(**checks: Callable[[], bool] | None) -> Callable[[], bool]:
    """`in_the_way` as the ``idle`` gate `releases.watch` takes."""
    return lambda: not in_the_way(**checks)


# -- what this machine says about how it updates ----------------------------------------
LAST: dict[str, Any] = {"tracking": "off", "checked_at": 0.0, "error": "", "commit": "", "following": ""}
"""The last look either loop took, for ``/health`` and so ``poolhouse pool status`` can
show a member's mode and when it last asked. Written by the loops, read by `state`."""

_AGE: dict[str, Asked[float]] = {}
_COMMIT: Asked[str] = Asked(lambda: installed_commit(), "", once=True)


def note(**fields: Any) -> None:
    """Record what a loop just did. Every field lands in `state`."""
    LAST.update(fields)


def commit_age_s(commit: str = "", checkout: Path | None = None, *, wait_s: float | None = None) -> float:
    """How old the commit this machine runs is, in seconds; 0 when there is no telling, or git has not said within ``wait_s``.

    Cached on the sha, because the beacon rebuilds its report every ten seconds and the
    answer cannot change without the process restarting onto a different commit.
    """
    if not commit:
        return 0.0
    if commit not in _AGE:
        _AGE[commit] = Asked(lambda: _age_s(commit, checkout), 0.0, once=True)
    return _AGE[commit].ask().get(wait_s)


def _age_s(commit: str, checkout: Path | None) -> float:
    where = checkout if checkout is not None else checkout_here()
    if where is None:
        return 0.0
    said = runtime_git.git(where, "log", "-1", "--format=%ct", check=False, timeout=15,
                           env=runtime_git.environment(account=True))
    return max(0.0, time.time() - float(said)) if said.isdigit() else 0.0


def _installed_commit(wait_s: float | None = None) -> str:
    """`measuring.installed_commit`, asked once: it shells out to git, and the beacon
    rebuilds its report every ten seconds. It cannot change without the process
    restarting. "" when git has not said within ``wait_s``."""
    return _COMMIT.ask().get(wait_s)


def state() -> dict[str, Any]:
    """What this machine runs and how it keeps current, for ``/health``.

    ``tracking`` is ``releases`` or ``off``; ``update_checked_at`` is when that was last looked
    at, so a screen can print "releases, 4m ago" rather than a claim nobody checked.
    ``following`` is where this process stands against the runtime `ensure` selected: on it, moving onto it, or what it waits for
    first (`follow_runtime`).
    """
    commit = _installed_commit(PEEK_S)   # a report goes without what git has not said: the folder may be one macOS withholds
    return {"version": current_version(), "commit": commit,
            "commit_age_s": commit_age_s(commit, wait_s=PEEK_S),
            "tracking": str(LAST.get("tracking") or "off"),
            "update_checked_at": float(LAST.get("checked_at") or 0.0),
            "update_error": str(LAST.get("error") or ""),
            "following": str(LAST.get("following") or "")}


def checkout_here() -> Path | None:
    """The git working tree this package is imported from, or None for a plain install."""
    return repo_root(Path(__file__).resolve().parent) or source_checkout()


def _same(a: str, b: str) -> bool:
    """Two shas, one of which may be short."""
    a, b = a.strip(), b.strip()
    if not a or not b:
        return False
    n = min(len(a), len(b))
    return n >= 7 and a[:n] == b[:n]


# -- putting the new code in charge -------------------------------------------------------
def restart_after_update() -> str:
    """Run the code that is now on disk. Says how, or "" when it could do nothing.

    A bundle relaunches itself -- that is the window coming back, and the headless binary
    too. Anything else asks `autostart`, which lets the login service bring the daemon back
    where there is one and re-execs where there is not.
    """
    if relaunch():
        return "relaunched"
    from . import autostart

    return autostart.restart()


def selected_commit() -> str:
    """The commit the machine's selected runtime was built from, or "" when none is selected."""
    try:
        row = json.loads((runtime.directory() / "selected.json").read_text(encoding="utf-8"))
        return str(row.get("commit", "")) if isinstance(row, dict) else ""
    except (OSError, ValueError):
        return ""


def _following(chosen: str, behind: bool, why: str) -> str:
    if not behind:
        return "on the selected runtime"
    return f"moves to {chosen[:7]} when nothing is running: {why}" if why else f"moving to {chosen[:7]}"


def follow_runtime(*, in_the_way: Callable[[], str], every: float = 60.0, first_after_s: float = 60.0,
                   retry_after_s: float = 300.0, rounds: int = 0,
                   admission: Callable[..., contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
                   leaving: Callable[[], None] = lambda: None,
                   stop: threading.Event | None = None) -> threading.Thread | None:
    """Restart this process onto the selected runtime when it is behind it and nothing is running, and say where it stands.

    ``in_the_way`` is why the process cannot be replaced now, or "" (`in_the_way`); a process that waits says what for in
    ``following`` (`state`), and moves on the first look that finds nothing in the way, with no one asked. ``leaving`` is called
    before the restart, which may end this process without running its exit work. The loop ends with ``stop`` being set (a
    test's end; a process has no other), with ``rounds``, or with the process. Returns None when no runtime is selected.
    A process that started its own replacement and is still here waits ``retry_after_s`` before it looks again.
    """
    if not selected_commit():
        return None
    halt = stop or threading.Event()

    def loop() -> None:
        halt.wait(first_after_s)
        seen = 0
        while not halt.is_set() and (not rounds or seen < rounds):
            seen += 1
            started = False
            try:
                chosen = selected_commit()
                behind = bool(chosen) and not _same(chosen, _installed_commit())
                why = in_the_way() if behind else ""
                note(following=_following(chosen, behind, why))

                def current(chosen=chosen) -> bool:
                    return selected_commit() == chosen and bool(chosen) and not _same(chosen, _installed_commit()) and not in_the_way()

                if behind and not why and current():
                    with admission(current):
                        if current():
                            note(commit=chosen)
                            leaving()
                            started = bool(restart_after_update())
            except Busy:
                pass
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                note(checked_at=time.time(), error=str(exc))
            # A replacement that was started ends this process; one that is refused (work began in the gap) leaves it here, so it looks
            # again once the replacement has had its time, and says again what it waits for.
            halt.wait(max(retry_after_s, every) if started else every)

    thread = threading.Thread(target=loop, daemon=True, name="follow-runtime")
    thread.start()
    return thread
