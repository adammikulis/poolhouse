"""Node runtime resolver plumbing on isolated temporary runtime trees."""
import pytest
from native_cargo import native_node_units, native_targets_built  # noqa: F401

NATIVE_TARGETS = ('review_runtime',)

@pytest.mark.slow
@pytest.mark.timeout(600, func_only=True)
def test_reviewer_runtime(native_targets_built):  # noqa: F811
    native_targets_built.run_targets(NATIVE_TARGETS)
