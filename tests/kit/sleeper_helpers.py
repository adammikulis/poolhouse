"""A sleeping subprocess for tests that need one."""

from __future__ import annotations

import subprocess
import sys


def sleeper(seconds: int = 600, *, start_new_session: bool = False) -> subprocess.Popen:
    """A real process that only sleeps for ``seconds`` seconds."""
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"], start_new_session=start_new_session)