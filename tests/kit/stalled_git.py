"""A stand-in for git in a folder the system withholds. Every start of git becomes a real Python process that sleeps, or says what macOS
says; ``unkillable`` makes it ignore being killed, as a process waiting in the kernel does."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
from pathlib import Path

from poolhouse import runtime_git, safelaunch

GIT = "the-git-that-is-stood-in-for"
DENIED = "fatal: Unable to read current working directory: Operation not permitted\n"
SLEEP_S = 120


class StalledGit:
    def __init__(self, *, denied: bool = False, unkillable: bool = False, sleep_s: int = SLEEP_S, pids: Path | None = None):
        self.command = [sys.executable, "-c", f"import sys; sys.stderr.write({DENIED!r}); sys.exit(128)" if denied
                        else f"import time; time.sleep({sleep_s})"]
        self.unkillable, self.pids = unkillable, pids
        self.started: list[subprocess.Popen] = []
        self.real = subprocess.Popen

    def install(self, set_attribute=setattr) -> StalledGit:
        """Stand in for every git this process starts, however it names one."""
        stand_in, real, which = self, self.real, safelaunch.which

        class Popen(real):
            def __init__(self, args, *more, **how):
                self.stood_in = isinstance(args, list) and bool(args) and args[0] == GIT
                super().__init__(stand_in.command if self.stood_in else args, *more, **how)
                if self.stood_in:
                    stand_in.started.append(self)
                    if stand_in.pids is not None:
                        with stand_in.pids.open("a", encoding="utf-8") as out:
                            out.write(f"{self.pid}\n")

            def kill(self):
                if not (self.stood_in and stand_in.unkillable):
                    super().kill()

            def terminate(self):
                if not (self.stood_in and stand_in.unkillable):
                    super().terminate()

        set_attribute(runtime_git, "program", lambda: GIT)
        set_attribute(safelaunch, "which", lambda name, *more, **how: GIT if name == "git" else which(name, *more, **how))
        set_attribute(subprocess, "Popen", Popen)
        return self

    def end(self) -> None:
        """Stop every stand-in. A check still under way off the calling thread then finishes against one that exits at once."""
        self.command = [sys.executable, "-c", "pass"]
        for process in list(self.started):
            with contextlib.suppress(OSError):
                self.real.kill(process)
        for thread in threading.enumerate():
            if thread.name == "asked":
                thread.join(timeout=30)
        for process in list(self.started):
            process.wait(timeout=30)
