"""Wait helper for test polling patterns."""

import time

import pytest


def wait(predicate, timeout=5):
    """Poll predicate until truthy or timeout, then fail with message."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.01)
    pytest.fail('Test predicate did not settle')
