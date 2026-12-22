"""A real Windows console launcher, running: an executable with a zip on the end that Python runs as its script."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psutil

REPO = Path(__file__).resolve().parents[2]


def stop(process: subprocess.Popen) -> None:
    """End a launcher this module started, with the interpreter it runs."""
    with contextlib.suppress(psutil.NoSuchProcess):
        mine = psutil.Process(process.pid)
        for one in [*mine.children(recursive=True), mine]:
            with contextlib.suppress(psutil.NoSuchProcess):
                one.kill()
    process.wait(timeout=30)


@contextlib.contextmanager
def running(folder: Path, name: str, *imports: str) -> Iterator[tuple[Path, subprocess.Popen]]:
    """Build the command `name` in `folder` the way an installer does, and run it: it imports `imports`, reads the installed
    distributions' metadata, as a long-running host does, and stays up."""
    from distlib.scripts import ScriptMaker

    code = folder / f"{name}-code"
    code.mkdir()
    (code / "holding.py").write_text("".join(f"import {one}\n" for one in imports) +
                                     "import importlib.metadata, time\n\n\ndef main():\n"
                                     "    list(importlib.metadata.distributions())\n"
                                     "    print('ready', flush=True)\n    time.sleep(120)\n")
    maker = ScriptMaker(None, str(folder))
    maker.variants = {""}
    maker.executable = sys.executable
    target = Path(maker.make(f"{name} = holding:main")[0])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(code), str(REPO / "src")])}
    process = subprocess.Popen([str(target)], env=env, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "ready"
        yield target, process
    finally:
        stop(process)
