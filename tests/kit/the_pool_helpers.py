"""Shared test helper for studio tests that need a pool node."""
import pytest


def the_pool():
    """Return an autouse fixture that provides studio_node to each test."""
    @pytest.fixture(autouse=True)
    def _the_pool(studio_node):
        """Studio scopes its records by the pool its node is in, so a node is there."""
        yield studio_node
    return _the_pool