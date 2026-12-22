"""Child processes and stand-in executables, for the tests that start, stop or run one."""

from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path


@contextlib.contextmanager
def sleeping(seconds: int = 60) -> Iterator[subprocess.Popen]:
    """A real process that only sleeps, killed and reaped when the block ends."""
    proc = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def ended(proc: subprocess.Popen, within: float = 10.0) -> bool:
    """Whether ``proc`` exits within ``within`` seconds."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(within)
    return proc.poll() is not None


def executable(path: Path, text: str = "#!/bin/sh\nexit 0\n") -> Path:
    """``text`` at ``path``, marked executable; the folder is made."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path
