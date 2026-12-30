"""Shared user fixture for autostart tests.

A plugin (``pytest_plugins = ["tests.kit.user_helpers"]``), so no test module imports a fixture by name.
"""

from __future__ import annotations

import pytest
from autostart_support import environment


@pytest.fixture
def user(tmp_path, monkeypatch):
    """Move the state root and the account home into tmp_path; returns the user home."""
    return environment(tmp_path, monkeypatch)
