"""What a closed Windows box (`sandbox.windows_container`) needs made for one launch: copies of the programs it may not read where they are, and
the relay that carries the one port it reaches, its model bridge, over a pipe the box alone is granted.

A launch nobody at this computer drives (`Spec.driven_by`) runs closed: it reads the working copy, its own home, Windows and the installed programs,
and reaches no network but the model bridge. The harness, the Python its client runs with and a git installed for one account are copied into
Poolhouse's state (`windows_container.mirror`), so no entry is put on a folder of the person's or of another program's.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import files, home, safelaunch
from poolhouse.isolation.pipe_serving import PipeConnection, PipeServer
from poolhouse.isolation.profile import base_python, git_directory
from poolhouse.isolation.refusals import IsolationRefused
from poolhouse.sandbox import windows, windows_container, windows_python, windows_relay

__all__ = ["Drives", "Programs", "Relay", "View", "programs", "view"]

PYTHON = ("DLLs", "Lib", "Library", "tcl")
"""The folders of an interpreter's install that are it: a box is given these and the files beside them, not its other environments or settings."""
WAIT_SECONDS = 3600.0
"""How long one direction of a relayed connection may say nothing: a model thinking about a long prompt says nothing for minutes."""


@dataclass(frozen=True, slots=True)
class Programs:
    """The programs a closed box runs, each where the box reads it."""

    python: str
    binary: str
    source: str
    """The harness's own files where they are (`_harness_files`), and ``install`` where the box reads them."""
    install: str
    git: str
    node: str = ""
    """The folder of a Node install (`_node_root`), or empty; a box sees it at a drive letter, since Node resolves every path from its root."""

    def of(self, program: str, was: str) -> str:
        """Where the box reads ``program``, which was ``was`` (the harness's binary) or a program of its own."""
        real = os.path.realpath(program)
        if real == os.path.realpath(was):
            return self.binary
        if os.path.normcase(real).startswith(os.path.normcase(self.source).rstrip("\\") + os.sep):
            return str(Path(self.install) / os.path.relpath(real, self.source))
        return _mirrored(real)


def _mirrored(source: str, folders: tuple[str, ...] | None = None) -> str:
    return windows_container.mirror(source, str(home.state("boxtools")), windows.open_to_boxes, folders)


def _shared(folder: str) -> bool:
    """Whether ``folder`` is or holds the home, or is a tree of the person's files or of many programs': no box is given a copy of one."""
    person, real = home.user_home(), os.path.normcase(os.path.realpath(folder)).rstrip("\\")
    local = Path(os.environ.get("LOCALAPPDATA") or person / "AppData" / "Local")
    clouds = [person / "OneDrive", *([Path(os.environ["ONEDRIVE"])] if os.environ.get("ONEDRIVE") else [])]
    theirs = [base / name for base in (person, *clouds) for name in ("Documents", "Downloads", "Desktop", "Pictures")]
    roaming = Path(os.environ.get("APPDATA") or person / "AppData" / "Roaming")
    held = (person, local, roaming)
    many = [*clouds, *theirs, *(person / name for name in (".local", ".local/bin", ".local/share", ".cargo", ".codex", ".claude", ".config", "bin", "scoop",
                                       "scoop/apps", "scoop/shims", "AppData/LocalLow"))]
    return (any(f"{os.path.normcase(os.path.realpath(each))}\\".startswith(real + "\\") for each in held)
            or real in {os.path.normcase(os.path.realpath(each)) for each in (*many, local / "Programs", roaming / "npm", tempfile.gettempdir())})


def _harness_files(binary: str) -> str:
    """What of the harness ``binary`` a closed box is given: its release folder when that is a layout it is known to need whole (Codex's, with
    its package record beside ``bin``), else the one file."""
    real = Path(os.path.realpath(binary))
    release = real.parent.parent
    return str(release) if real.parent.name == "bin" and (release / "codex-package.json").is_file() and not _shared(str(release)) else str(real)


def _git_root(folder: str) -> str:
    """The Git for Windows install ``folder``, the one a git is in, belongs to: the folder itself names it, or for a shim git does. Refused when
    neither is such an install, since what lies around a lone ``git.exe`` is the person's."""
    def install(root: Path) -> bool:
        return ((root / "cmd" / "git.exe").is_file() and any((root / each / "libexec" / "git-core").is_dir() for each in ("mingw64", "clangarm64"))
                and not _shared(str(root)))

    real = Path(os.path.realpath(folder))
    for root in (real.parent, real.parent.parent):
        if install(root):
            return str(root)
    with contextlib.suppress(OSError, subprocess.SubprocessError, IndexError):
        said = subprocess.run([str(real / "git.exe"), "--exec-path"], capture_output=True, text=True, timeout=30, check=True,
                              creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
        if said and install(root := Path(os.path.realpath(said)).parents[2]):
            return str(root)
    raise IsolationRefused(f"The git in {real} is not part of a Git for Windows installation, so no copy of it can be made for the sandbox "
                           "without copying your files around it; put a Git for Windows installation first on PATH.")


def _node_root() -> str:
    """The folder of the Node install on ``PATH``: ``node.exe`` with the npm it comes with. Empty for a lone ``node.exe`` or a shim, since what lies
    around one is not Node's."""
    if not (found := safelaunch.which("node")):
        return ""
    root = Path(os.path.realpath(found)).parent
    whole = (root / "node.exe").is_file() and (root / "node_modules" / "npm" / "bin" / "npm-cli.js").is_file()
    return str(root) if whole and not _shared(str(root)) else ""


def programs(binary: str, python: str, git: str) -> Programs:
    """The files of the harness ``binary``, the interpreter ``python`` and the folder ``git`` of a git, copied where a box cannot read them."""
    real = os.path.realpath(binary)
    install = _harness_files(real)
    tree = _mirrored(install)
    copied = tree if install == real else str(Path(tree) / os.path.relpath(real, install))
    prefix = os.path.realpath(sys.base_prefix)
    if _shared(prefix) and not windows_container.readable(prefix):
        raise IsolationRefused(f"Python is installed in {prefix}, which also holds your own files, so no copy of it can be made for the sandbox.")
    interpreter = str(Path(_mirrored(prefix, PYTHON)) / os.path.relpath(os.path.realpath(python), prefix))
    if git and not windows_container.readable(git):
        root = _git_root(git)
        real_git, install_of_git = Path(os.path.realpath(git)), Path(os.path.realpath(root))
        # a shim's folder is not in the install, and may be on another drive
        within = real_git.relative_to(install_of_git) if real_git.is_relative_to(install_of_git) else Path("cmd")
        git = str(Path(_mirrored(root)) / within)
    node = _node_root()
    return Programs(interpreter, copied, install, tree, git, _mirrored(node, ("node_modules",)) if node else "")


class Drives:
    """The drive letters a launch's box sees its working copy and its home at (`windows_container.mapped`), until `stop`."""

    def __init__(self, *folders: str) -> None:
        _sweep_drives()
        self.folders = folders
        self.letters: list[str] = []
        records = home.state("boxdrives")
        records.mkdir(parents=True, exist_ok=True)
        self.record = records / f"{os.getpid()}.{secrets.token_hex(8)}.json"
        try:
            for folder in folders:
                self.letters.append(windows_container.mapped(folder))
                # written after each: a launcher killed from outside runs nothing more, and the next launch removes what is listed
                files.write_json(self.record, list(zip(self.letters, folders, strict=False)))
        except OSError:
            self.stop()
            raise

    def root(self, at: int) -> str:
        """The root the folder ``at`` is seen at."""
        return self.letters[at] + "\\"

    def seen(self, path: str) -> str:
        """``path``, of one of the folders, as the box sees it; unchanged when it is in none."""
        for at, folder in enumerate(self.folders):
            if os.path.normcase(path) == os.path.normcase(folder):
                return self.root(at)
            if os.path.normcase(path).startswith(os.path.normcase(folder) + os.sep):
                return self.root(at) + os.path.relpath(path, folder)
        return path

    def stop(self) -> None:
        for letter, folder in zip(self.letters, self.folders, strict=False):
            windows_container.unmapped(letter, folder)
        self.letters = []
        self.record.unlink(missing_ok=True)


def _sweep_drives() -> None:
    """Remove the drive letters of launches whose launcher no longer runs."""
    import psutil

    for record in home.state("boxdrives").glob("*.json"):
        owner = record.name.partition(".")[0]
        if owner.isdigit() and not psutil.pid_exists(int(owner)):
            for letter, folder in files.read_json(record, []):
                windows_container.unmapped(letter, folder)
            record.unlink(missing_ok=True)


class Relay:
    """The launcher's end of the box's one connection: a pipe the box of ``box`` alone is granted, each connection carried to ``127.0.0.1:port``.
    ``local`` is the port of the box's own loopback that the box's end listens on."""

    def __init__(self, port: int, box: str, admit: Callable[[int], bool]) -> None:
        self.port = port
        self.name = r"\\.\pipe\poolhouse-model-" + secrets.token_hex(16)
        self.local = _free_port(port)
        self.server = PipeServer(self.name, self._carry, sid=box, admit=admit)
        self.script = Path(windows_relay.__file__).read_text(encoding="utf-8")

    def start(self) -> None:
        self.server.start()

    def stop(self) -> None:
        self.server.stop()

    def helper(self, python: str, script: str) -> tuple[str, ...]:
        """The command the box runs beside the harness: ``script`` is where `script` was written for it."""
        return (python, "-I", script, str(self.local), self.name)

    def _carry(self, pipe: PipeConnection) -> None:
        pipe.settimeout(WAIT_SECONDS)
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as server:
            server.settimeout(None)

            def answers() -> None:
                try:
                    while data := server.recv(65536):
                        pipe.sendall(data)
                except OSError:
                    pass
                finally:
                    pipe.close()

            back = threading.Thread(target=answers, daemon=True)
            back.start()
            try:
                while data := pipe.recv(65536):
                    server.sendall(data)
            except OSError:
                pass
            finally:
                back.join()


def _free_port(avoid: int) -> int:
    """A port of the loopback nothing listens on now, not ``avoid``: the box listens on it itself, in its own loopback."""
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            if (port := probe.getsockname()[1]) != avoid:
                return port


@dataclass(frozen=True, slots=True)
class View:
    """What a launch's box is told: the model's port on its loopback, the interpreter and programs it runs and how it sees the launch's folders. For
    a box that is not closed these are the computer's own."""

    port: int
    python: str
    install: str
    home: Path
    """The agent home as the box sees it."""
    program: Callable[[str], str]
    seen: Callable[[str], str] = str
    shims: tuple[str, ...] = ()
    mirrored: str = ""
    git: str = ""
    helper: tuple[str, ...] = ()
    node: str = ""


def view(closed: bool, parts: Any, harness: tuple[str, str], port: int, folders: tuple[str, Path]) -> View:
    """The `View` of the launch ``parts`` (`confinement.Parts`) of the ``harness`` binary and its install tree: for a closed box, its programs copied
    where it reads them, its relay to ``port`` started and ``folders``, the stage and the agent home, mapped, each on the launch's stack."""
    binary, install = harness
    stage, agent_home = folders
    python = base_python() if parts.admission.box else os.path.realpath(sys.executable)
    if not closed:
        return View(port, python, install, agent_home, os.path.realpath)
    made = programs(binary, python, next(iter(git_directory()), ""))
    relay = Relay(port, parts.admission.box, parts.admission)
    relay.start()
    parts.stack.append(relay)
    drives = Drives(stage, str(agent_home), *([made.node] if made.node else []))
    parts.stack.append(drives)
    script = agent_home / "bin" / "relay.py"
    for path, text in ((agent_home / "lib" / "sitecustomize.py", Path(windows_python.__file__).read_text(encoding="utf-8")), (script, relay.script)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(stat.S_IRUSR)
    # the harness is run by the copy the box reads
    return View(relay.local, made.python, made.install, Path(drives.seen(str(agent_home))), lambda program: made.of(program, binary), drives.seen,
                (drives.seen(str(agent_home / "lib")),), made.python, made.git, relay.helper(made.python, drives.seen(str(script))),
                drives.seen(made.node) if made.node else "")
