"""The environment received tests run in, already there in a test's own state (plumbing: `pool_check.runner_env`)."""

from __future__ import annotations

import pytest
from pool_check.runner_env import build_here


@pytest.fixture(autouse=True)
def runner_is_there():
    """Import this into a module whose tests run a shard."""
    build_here()
