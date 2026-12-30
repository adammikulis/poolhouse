"""Environment helpers for testslots tests."""

import os


def _env(tmp_path, budget="4", extra_dropped=None, **extra):
    """Build a test environment with isolated slots and budget."""
    dropped = {"DEV_TEST_REMOTE_LEASE", "DEV_TEST_LEASE"} | (extra_dropped or set())
    inherited = {k: v for k, v in os.environ.items() if k not in dropped}
    return {**inherited, "DEV_TEST_SLOTS_DIR": str(tmp_path / "slots"), "DEV_TEST_BUDGET": str(budget),
            "DEV_TEST_WAIT_S": "60", **extra}