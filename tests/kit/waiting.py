"""Wait for something a thread or a child process does, and name what never happened."""

from __future__ import annotations

import time
from collections.abc import Callable


def wait_until(predicate: Callable[[], object], timeout: float = 30.0, interval: float = 0.02, *, what: str | Callable[[], object] = "") -> object:
    """The first truthy ``predicate()`` within ``timeout`` seconds; AssertionError naming ``what`` (text, or a function read when it fails) otherwise."""
    end = time.monotonic() + timeout
    while True:
        got = predicate()
        if got:
            return got
        if time.monotonic() >= end:
            named = what() if callable(what) else what
            raise AssertionError(f"timed out after {timeout:g}s waiting until {named or 'the condition held'}")
        time.sleep(interval)
