"""What a closed Windows box (`sandbox.windows_container`) needs made for one launch: copies of the programs it may not read where they are, and
the relay that carries the one port it reaches, its model bridge, over a pipe the box alone is granted.

A launch nobody at this computer drives (`Spec.driven_by`) runs closed: it reads the working copy, its own home, Windows and the installed programs,
and reaches no network but the model bridge. The harness, the Python its client runs with and a git installed for one account are copied into
Poolhouse's state (`windows_container.mirror`), so no entry is put on a folder of the person's or of another program's.
"""

from __future__ import annotations

import os
import secrets
import socket
import stat
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import home
from poolhouse.isolation.pipe_serving import PipeConnection, PipeServer
from poolhouse.isolation.profile import base_python, git_directory
from poolhouse.sandbox import windows, windows_container, windows_python, windows_relay

__all__ = ["Drives", "Programs", "Relay", "View", "programs", "view"]

WAIT_SECONDS = 3600.0
"""How long one direction of a relayed connection may say nothing: a model thinking about a long prompt says nothing for minutes."""


@dataclass(frozen=True, slots=True)
class Programs:
    """The programs a closed box runs, each where the box reads it."""

    python: str
    binary: str
    install: str
    git: str

    def of(self, program: str, was: str, install: str) -> str:
        """Where the box reads ``program``, which was ``was`` (the harness's binary, in its ``install`` tree) or a program of its own."""
        real = os.path.realpath(program)
        if real == os.path.realpath(was):
            return self.binary
        if os.path.normcase(real).startswith(os.path.normcase(install).rstrip("\\") + os.sep):
            return str(Path(self.install) / os.path.relpath(real, install))
        return _mirrored(real)


def _mirrored(source: str) -> str:
    return windows_container.mirror(source, str(home.state("boxtools")), windows.open_to_boxes)


def programs(binary: str, install: str, python: str, git: str) -> Programs:
    """``binary`` of the harness in its ``install`` tree, the interpreter ``python`` and the folder ``git`` of a git, copied where a box cannot read them."""
    real = os.path.realpath(binary)
    tree = _mirrored(install)
    copied = tree if os.path.realpath(install) == real else str(Path(tree) / os.path.relpath(real, install))
    prefix = os.path.realpath(sys.base_prefix)
    interpreter = str(Path(_mirrored(prefix)) / os.path.relpath(os.path.realpath(python), prefix))
    if git and not windows_container.readable(git):   # a git of one account: its whole install, which its own folder lies in
        git = str(Path(_mirrored(str(Path(git).parent))) / Path(git).name)
    return Programs(interpreter, copied, tree, git)


class Drives:
    """The drive letters a launch's box sees its working copy and its home at (`windows_container.mapped`), until `stop`."""

    def __init__(self, *folders: str) -> None:
        self.folders = folders
        self.letters: list[str] = []
        try:
            for folder in folders:
                self.letters.append(windows_container.mapped(folder))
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


def view(closed: bool, parts: Any, harness: tuple[str, str], port: int, folders: tuple[str, Path]) -> View:
    """The `View` of the launch ``parts`` (`confinement.Parts`) of the ``harness`` binary and its install tree: for a closed box, its programs copied
    where it reads them, its relay to ``port`` started and ``folders``, the stage and the agent home, mapped, each on the launch's stack."""
    binary, install = harness
    stage, agent_home = folders
    python = base_python() if parts.admission.box else os.path.realpath(sys.executable)
    if not closed:
        return View(port, python, install, agent_home, os.path.realpath)
    made = programs(binary, install, python, next(iter(git_directory()), ""))
    relay = Relay(port, parts.admission.box, parts.admission)
    relay.start()
    parts.stack.append(relay)
    drives = Drives(stage, str(agent_home))
    parts.stack.append(drives)
    script = agent_home / "bin" / "relay.py"
    for path, text in ((agent_home / "lib" / "sitecustomize.py", Path(windows_python.__file__).read_text(encoding="utf-8")), (script, relay.script)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(stat.S_IRUSR)
    # the harness is run by the copy the box reads
    return View(relay.local, made.python, made.install, Path(drives.seen(str(agent_home))), lambda program: made.of(program, binary, install), drives.seen,
                (drives.seen(str(agent_home / "lib")),), made.python, made.git, relay.helper(made.python, drives.seen(str(script))))
