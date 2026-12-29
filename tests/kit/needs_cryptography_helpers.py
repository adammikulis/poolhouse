"""A test fixture that skips when the cryptography module is not installed."""

import pytest


@pytest.fixture(autouse=True)
def needs_cryptography():
    pytest.importorskip("cryptography")