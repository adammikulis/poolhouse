"""Removing an installed ml-stack 0.2 so that Poolhouse can take its place on this computer.

ml-stack is the earlier name of this program. Its daemon listens on the same port and can start at login, so Poolhouse cannot serve
beside it. Nothing of it is read or converted: its start-up entries, processes, commands, app, program folders and pool state are
removed. What the person made stays (`KEPT`, the model cache and a source checkout). While ml-stack still runs work (a job, a
benchmark, a model server) nothing is removed and no work is ended: the next start tries again.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from poolhouse import home, procscan
from poolhouse.log import say, warn

__all__ = ["KEPT", "Outcome", "Places", "Tools", "here", "present", "remove"]

KEPT = {"": ("bench", "train", "worlds", "ingest"), "traind": ("files", "models")}
"""What the person made, by the folder of ml-stack's state it lies in: measurements, training outputs, worlds, ingested data, files
pushed to the machine and models."""

_AGENTS = ("com.ml-stack.traind", "com.ml-stack.llama-build")
_DAEMONS = ("com.ml-stack.traind", "com.ml-stack.traind.system")
_TASKS = ("com.ml-stack.traind", "com.ml-stack.traind.login", "com.ml-stack.traind.system", "MLStackLlamaBuild")
_LOGIN = ("com.ml-stack.traind", "com.ml-stack.traind.login")
_WINDOW = "ml-stack-app"
_SERVING = ("ml-stack-traind", "ml-stack-headless", _WINDOW)
"""The programs that are the daemon and the window, not work: they are stopped."""
_SERVING_MODULES = ("ml_stack.fleet.daemon", "ml_stack.fleet.launch")
_LOOKS = 3


@dataclass(frozen=True, slots=True)
class Places:
    """Where an ml-stack install can be on one computer."""

    home: Path
    local: Path
    appdata: Path
    system: Path | None = None
    """The folder the computer-wide places lie under; None leaves them alone (a redirected home is not this account's own)."""
    platform: str = sys.platform

    @property
    def state(self) -> Path:
        return self.home / ".ml-stack"


def here(account: Path | None = None) -> Places:
    """This computer's places. ``account`` names the home of the account an installer run as root installs for."""
    user = account or home.user_home()
    try:
        own = account is not None or (not home.under_test() and user.resolve() == home.account_home())
    except OSError:
        own = False
    local, appdata = user / "AppData" / "Local", user / "AppData" / "Roaming"
    system = None
    if own:
        if account is None:
            local = Path(os.environ.get("LOCALAPPDATA") or local)
            appdata = Path(os.environ.get("APPDATA") or appdata)
        system = Path(f"{os.environ.get('SYSTEMDRIVE', 'C:')}/" if sys.platform == "win32" else "/")
    return Places(user, local, appdata, system)


def _run(argv: list[str]) -> int:
    try:
        return subprocess.run(argv, capture_output=True, check=False, timeout=120).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def _processes() -> list[tuple[int, int, list[str]]]:
    return [(proc.pid, info["ppid"] or 0, list(info["cmdline"] or ())) for proc, info in procscan.readable(["ppid", "cmdline"])]


def _stop(pids: Iterable[int]) -> None:
    found = []
    for pid in pids:
        with suppress(psutil.Error):
            process = psutil.Process(pid)
            process.terminate()
            found.append(process)
    for process in psutil.wait_procs(found, timeout=15)[1]:
        with suppress(psutil.Error):
            process.kill()


@dataclass(frozen=True, slots=True)
class Tools:
    """What the removal does to the running computer."""

    run: Callable[[list[str]], int] = _run
    processes: Callable[[], list[tuple[int, int, list[str]]]] = _processes
    stop: Callable[[Iterable[int]], None] = _stop
    sleep: Callable[[float], None] = time.sleep


@dataclass(slots=True)
class Outcome:
    removed: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    waiting: str = ""
    started_at_login: bool = False
    """Whether ml-stack was set to start at login."""


def _agents(places: Places) -> list[Path]:
    if places.platform != "darwin":
        return []
    found = [places.home / "Library" / "LaunchAgents" / f"{label}.plist" for label in _AGENTS]
    if places.system is not None:
        found += [places.system / "Library" / "LaunchDaemons" / f"{label}.plist" for label in _DAEMONS]
    return [path for path in found if path.is_file()]


def _startup(places: Places) -> list[Path]:
    path = places.appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "ml-stack-traind.cmd"
    return [path] if places.platform == "win32" and path.is_file() else []


def _children(folder: Path, keep: tuple[str, ...] = ()) -> list[Path]:
    try:
        return sorted(child for child in folder.iterdir() if child.name not in keep)
    except OSError:
        return []


def _programs(places: Places) -> list[Path]:
    """Folders and apps that hold only ml-stack's program."""
    found = [places.state / "venv", places.home / "Applications" / "ml-stack.app"]
    if places.platform == "win32":
        found += [*_children(places.local / "ml-stack", keep=("src",)), places.local / "Programs" / "ml-stack"]
        if places.system is not None:
            found.append(places.system / "ProgramData" / "ml-stack")
    elif places.system is not None:
        found += [places.system / "opt" / "ml-stack", places.system / "Applications" / "ml-stack.app"]
    return [path for path in found if path.exists() or path.is_symlink()]


def _state(places: Places) -> list[Path]:
    """What of ml-stack's state and cache goes: everything but what the person made."""
    found = _children(places.state, keep=(*KEPT[""], "traind"))
    found += _children(places.state / "traind", keep=KEPT["traind"])
    cache = places.home / ".cache" / "ml_stack"
    return found + ([cache] if cache.exists() else [])


def present(places: Places | None = None) -> bool:
    """Whether an ml-stack install, or state of one that goes, is on this computer. It only looks at files."""
    places = places or here()
    return bool(_agents(places) or _startup(places) or _programs(places) or _state(places))


def _inside(argument: str, roots: list[Path]) -> bool:
    """Whether a command-line argument is a file under one of ``roots``, by its name or by where it leads."""
    if os.sep not in argument and "/" not in argument:
        return False
    path = Path(argument)
    try:
        ways = (path.absolute(), path.parent.resolve() / path.name, path.resolve())
    except OSError:
        return False
    return any(way.is_relative_to(root) for way in ways for root in roots)


def _module(argv: list[str]) -> str:
    return next((argv[at + 1] for at, word in enumerate(argv[:-1]) if word == "-m"), "")


def _name(word: str) -> str:
    return word.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".exe").removesuffix(".cmd")   # Windows starts it from a .cmd


def _serving(argv: list[str]) -> bool:
    """Whether a command line of ml-stack is the daemon or the window rather than work."""
    if _module(argv) in _SERVING_MODULES:
        return True
    for at, word in enumerate(argv[:3]):
        name = _name(word)
        if name in _SERVING:
            return True
        if name == "ml-stack":   # bare or with flags it is the daemon; with a command word it runs that command
            return all(rest.startswith("-") or rest.isdigit() for rest in argv[at + 1:])
    return False


def _running(places: Places, tools: Tools) -> tuple[list[int], list[str]]:
    """The daemon and window processes of ml-stack, and the names of the ones doing work."""
    roots = [way for root in (places.state, *_programs(places)) for way in (root, root.resolve())]
    table = {pid: (parent, argv) for pid, parent, argv in tools.processes()
             if pid != os.getpid() and not (argv and _name(argv[0]) == "conhost")}   # a Windows console window is nobody's work
    old = {pid for pid, (_parent, argv) in table.items()
           if (places.system is not None and _module(argv).startswith("ml_stack.")) or any(_inside(a, roots) for a in argv[:3])}
    serving = {pid for pid in old if _serving(table[pid][1])}
    window = {pid for pid in old if any(_name(word) == _WINDOW for word in table[pid][1][:1])}
    while True:   # what the daemon started is its work; what the window starts beside the daemon (its web views) is the window
        more = {pid for pid, (parent, _argv) in table.items() if parent in old and pid not in old}
        if not more:
            break
        old |= more
        drawn = {pid for pid in more if table[pid][0] in window and not _serving(table[pid][1])}
        window |= drawn
        serving |= drawn | {pid for pid in more if _serving(table[pid][1])}
    working = [" ".join(table[pid][1][:3]) or f"process {pid}" for pid in sorted(old - serving)]
    return sorted(serving), working


def _delete(path: Path, outcome: Outcome) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            return
    except OSError as exc:
        outcome.left.append(f"{path} ({exc.strerror or exc})")
        return
    outcome.removed.append(str(path))


def _links(places: Places) -> Iterator[Path]:
    """The commands on the PATH that are links into ml-stack's program."""
    folders = [places.home / ".local" / "bin"]
    if places.system is not None and places.platform != "win32":
        folders.append(places.system / "usr" / "local" / "bin")
    roots = [places.state / "venv"]
    if places.system is not None:
        roots.append(places.system / "opt" / "ml-stack")
    roots = [way for root in roots for way in (root, root.resolve())]
    for folder in folders:
        for path in sorted(folder.glob("ml-stack*")):
            if path.is_symlink() and _inside(str(folder / path.readlink()), roots):
                yield path


def _unregister(places: Places, tools: Tools, outcome: Outcome) -> None:
    """Take away what starts ml-stack by itself, noting whether it started at login."""
    for path in _agents(places):
        outcome.started_at_login |= path.stem in _LOGIN
        tools.run(["launchctl", "unload", "-w", str(path)])
        _delete(path, outcome)
    if places.platform != "win32":
        return
    if places.system is not None:
        for name in _TASKS:
            if tools.run(["schtasks", "/Query", "/TN", name]):
                continue
            outcome.started_at_login |= name in _LOGIN
            tools.run(["schtasks", "/End", "/TN", name])
            if tools.run(["schtasks", "/Delete", "/F", "/TN", name]):
                outcome.left.append(f"the scheduled task {name}")
            else:
                outcome.removed.append(f"the scheduled task {name}")
    for path in _startup(places):
        outcome.started_at_login = True
        _delete(path, outcome)


def remove(places: Places | None = None, tools: Tools | None = None) -> Outcome:
    """Remove ml-stack from this computer, or say what it is still running and remove nothing."""
    places, tools, outcome = places or here(), tools or Tools(), Outcome()
    if not present(places):
        return outcome
    for look in range(_LOOKS):
        serving, working = _running(places, tools)
        if not working:
            break
        if look + 1 < _LOOKS:
            tools.sleep(2.0)
    else:
        outcome.waiting = ", ".join(working[:3])
        warn(f"ml-stack is still running work ({outcome.waiting}); it stays until that has ended, and the next start removes it")
        return outcome
    _unregister(places, tools, outcome)
    serving, _working = _running(places, tools)
    tools.stop(serving)
    for link in _links(places):
        _delete(link, outcome)
    uninstaller = places.local / "ml-stack" / "uninstall.exe"
    if places.platform == "win32" and places.system is not None and uninstaller.is_file():
        tools.run([str(uninstaller), "/S", f"_?={uninstaller.parent}"])   # its Start menu entry; `_?=` makes it wait
    for path in [*_programs(places), *_state(places)]:
        _delete(path, outcome)
    for folder in (places.state / "traind", places.state, places.local / "ml-stack"):
        with suppress(OSError):
            folder.rmdir()   # only when nothing is left in it
    if outcome.removed:
        say(f"the earlier ml-stack install is removed ({len(outcome.removed)} items); "
            "models and the files you made stay")
    for left in outcome.left:
        warn(f"ml-stack: could not remove {left}")
    return outcome
