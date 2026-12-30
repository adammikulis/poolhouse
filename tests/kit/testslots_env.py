"""The environment of a test's own ``scripts/testslots.py`` slots."""

from __future__ import annotations

import os
from pathlib import Path

LEASE = ("DEV_TEST_REMOTE_LEASE", "DEV_TEST_LEASE")
"""A lease the running test run holds, which the test's own run must not inherit."""
CLASS = (*LEASE, "DEV_TEST_CLASS", "DEV_TEST_ESTIMATE_S", "DEV_TEST_HISTORY")
"""``LEASE`` and what says how urgent and how long the running test run is."""


def slot_env(tmp_path: Path, budget: int | str = 4, drop: tuple[str, ...] = LEASE, **extra: str) -> dict:
    """This process's environment without ``drop``, with slots of ``budget`` under ``tmp_path`` and any ``extra``."""
    inherited = {name: value for name, value in os.environ.items() if name not in drop}
    return {**inherited, "DEV_TEST_SLOTS_DIR": str(tmp_path / "slots"), "DEV_TEST_BUDGET": str(budget), "DEV_TEST_WAIT_S": "60", **extra}
