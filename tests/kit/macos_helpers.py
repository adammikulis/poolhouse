"""Platform guards shared by macOS-only test files."""
import sys

import pytest


def require_macos(reason: str) -> None:
    """Skip the test when the platform is not macOS, with ``reason`` explaining why."""
    if sys.platform != "darwin":
        pytest.skip(reason)
