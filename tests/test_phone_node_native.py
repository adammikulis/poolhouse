"""Whether a phone's node is started with the phone (`membership::active_member`, which the app's boot receiver asks)."""
import pytest
from native_cargo import native_node_units, native_targets_built  # noqa: F401 (fixtures)

NATIVE_TARGETS = ('phone_start',)


@pytest.mark.timeout(120, func_only=True)
def test_only_an_active_member_of_a_pool_is_started_with_the_phone(native_targets_built):  # noqa: F811
    native_targets_built.run_targets(NATIVE_TARGETS)
