"""Shared polling helpers for tests."""

from __future__ import annotations

import time
from collections.abc import Callable


def until(
    predicate: Callable[[], bool],
    seconds: float = 10.0,
    poll_interval: float = 0.02
) -> bool:
    """
    Poll a predicate until it returns True or the timeout expires.
    
    Args:
        predicate: A callable that returns True when the condition is met
        seconds: Maximum time to wait in seconds
        poll_interval: Time between checks in seconds
    
    Returns:
        True if the predicate returned True before timeout, False otherwise
    """
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(poll_interval)
    return predicate()
